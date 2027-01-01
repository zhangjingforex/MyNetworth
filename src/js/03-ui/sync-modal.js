  // --- Modals, Guided Fidelity Sync, Drag-and-Drop Importer & Watcher Controls ---
  let confirmResolver = null;

  function switchSyncModalTab(tabName) {
    APP.syncModalTab = (tabName === "files" || tabName === "plaid" || tabName === "cloud" || tabName === "wifi" || tabName === "github") ? tabName : "snaptrade";
    document.querySelectorAll(".sync-mode-tab").forEach((btn) => {
      const act = btn.dataset.syncTab === APP.syncModalTab;
      btn.classList.toggle("active", act);
      btn.setAttribute("aria-selected", String(act));
    });
    const stTab = document.getElementById("sync-tab-snaptrade");
    const plTab = document.getElementById("sync-tab-plaid");
    const fiTab = document.getElementById("sync-tab-files");
    const wfTab = document.getElementById("sync-tab-wifi");
    const ghTab = document.getElementById("sync-tab-github");
    const clTab = document.getElementById("sync-tab-cloud");
    if (stTab) stTab.hidden = APP.syncModalTab !== "snaptrade";
    if (plTab) plTab.hidden = APP.syncModalTab !== "plaid";
    if (fiTab) fiTab.hidden = APP.syncModalTab !== "files";
    if (wfTab) wfTab.hidden = APP.syncModalTab !== "wifi";
    if (ghTab) ghTab.hidden = APP.syncModalTab !== "github";
    if (clTab) clTab.hidden = APP.syncModalTab !== "cloud";
  }

  function openModal(id) {
    const m = document.getElementById(id);
    if (!m) return;
    m.hidden = false;
    if (id === "sync-modal") {
      switchSyncModalTab(APP.serverMode ? APP.syncModalTab : "files");
      renderSyncModalState();
    }
    if (isZh()) translateDomTree(m);
  }

  function closeModal(id) {
    const m = document.getElementById(id);
    if (m) m.hidden = true;
  }

  function closeAllModals() {
    document.querySelectorAll(".modal-backdrop").forEach((m) => { m.hidden = true; });
  }

  function askConfirm(title, message) {
    return new Promise((resolve) => {
      confirmResolver = resolve;
      const t = document.getElementById("confirm-title");
      const m = document.getElementById("confirm-msg");
      if (t) t.textContent = title;
      if (m) m.textContent = message;
      openModal("confirm-modal");
    });
  }

  function initSyncModal() {
    // Modal close buttons & backdrop click
    document.querySelectorAll("[data-close]").forEach((btn) => {
      btn.addEventListener("click", () => closeModal(btn.dataset.close));
    });
    document.querySelectorAll(".modal-backdrop").forEach((bd) => {
      bd.addEventListener("click", (e) => {
        if (e.target === bd) bd.hidden = true;
      });
    });

    const okBtn = document.getElementById("confirm-ok");
    const cancelBtn = document.getElementById("confirm-cancel");
    if (okBtn) {
      okBtn.addEventListener("click", () => {
        closeModal("confirm-modal");
        if (confirmResolver) { confirmResolver(true); confirmResolver = null; }
      });
    }
    if (cancelBtn) {
      cancelBtn.addEventListener("click", () => {
        closeModal("confirm-modal");
        if (confirmResolver) { confirmResolver(false); confirmResolver = null; }
      });
    }

    // Open sync modal buttons
    const openBtn = document.getElementById("open-sync-btn");
    const emptySyncBtn = document.getElementById("empty-sync-btn");
    const quickSyncBtn = document.getElementById("quick-snap-sync-btn");
    if (openBtn) openBtn.addEventListener("click", () => openModal("sync-modal"));
    if (emptySyncBtn) emptySyncBtn.addEventListener("click", () => openModal("sync-modal"));
    if (quickSyncBtn) {
      quickSyncBtn.addEventListener("click", () => {
        if (APP.snaptrade && APP.snaptrade.registered) runSnapTradeSyncUI();
        if (APP.plaid && APP.plaid.linkedItemsCount > 0) runPlaidSyncUI(false);
        if (APP.wifiSync && APP.wifiSync.peerReady && !APP.wifiSync.syncing) runWifiSyncUI();
        if (APP.githubSync && APP.githubSync.ready && !APP.githubSync.syncing) runGitHubSyncUI(false);
        if (APP.gdrive && APP.gdrive.ready && !APP.gdrive.syncing) runGDriveSyncUI(false);
      });
    }

    // Sync modal tab switchers
    document.querySelectorAll(".sync-mode-tab").forEach((btn) => {
      btn.addEventListener("click", () => {
        switchSyncModalTab(btn.dataset.syncTab);
        renderSyncModalState();
      });
    });

    // SnapTrade Direct OAuth Sync Form & Actions
    const stForm = document.getElementById("st-config-form");
    if (stForm) {
      stForm.addEventListener("submit", async (e) => {
        e.preventDefault();
        const saveBtn = document.getElementById("st-save-btn");
        const authMode = (document.getElementById("st-auth-mode").value || "personal").trim();
        const cid = (document.getElementById("st-client-id").value || "").trim();
        const ckey = (document.getElementById("st-consumer-key").value || "").trim();
        const uid = (document.getElementById("st-user-id").value || "").trim();
        const usec = (document.getElementById("st-user-secret").value || "").trim();
        const brokerSlug = (document.getElementById("st-broker-slug").value || "").trim();
        const onlyFidelity = Boolean(document.getElementById("st-only-fidelity").checked);
        const autoSyncMarketOpenMinutes = Number((document.getElementById("st-auto-open-interval") || {}).value || 0);
        const autoSyncMarketClosedMinutes = Number((document.getElementById("st-auto-closed-interval") || {}).value || 0);

        if (saveBtn) { saveBtn.disabled = true; saveBtn.textContent = "Verifying..."; }
        try {
          const st = await saveSnapTradeConfig({
            authMode,
            clientId: cid,
            consumerKey: ckey || undefined,
            userId: uid || undefined,
            userSecret: usec || undefined,
            brokerSlug,
            onlyFidelity,
            autoSyncMarketOpenMinutes,
            autoSyncMarketClosedMinutes,
          });
          document.getElementById("st-consumer-key").value = "";
          document.getElementById("st-user-secret").value = "";
          const acctHint = st.connectedAccountsCount > 0
            ? ` Found ${st.connectedAccountsCount} linked account(s) — click "Sync Accounts Now" in Step 3!`
            : ` Now click Step 2 ("Connect Institution") to link Fidelity, Charles Schwab, Citi, Bank of America, or other accounts.`;
          setSnapTradeFeedback(`SnapTrade ${st.authMode === "personal" ? "Personal" : "Commercial"} keys verified & saved locally (0600).${acctHint}`, "ok");
          showToast(st.connectedAccountsCount > 0 ? `SnapTrade verified (${st.connectedAccountsCount} accounts found)!` : "SnapTrade verified! Link your accounts in Step 2.", "ok");
        } catch (err) {
          setSnapTradeFeedback(err.message, "err");
          showToast(err.message, "err", 5000);
        } finally {
          if (saveBtn) { saveBtn.disabled = false; saveBtn.textContent = "Save & Verify Keys"; }
          renderSyncModalState();
        }
      });
    }

    const openConnectPortal = async (brokerOverride) => {
      try {
        const uri = await requestSnapTradeConnectUrl(brokerOverride);
        setSnapTradeFeedback("Opened SnapTrade OAuth Connection Portal in a new tab. Once linked, return here and click 'Sync Accounts Now'.", "ok");
        window.open(uri, "_blank", "noopener,noreferrer");
      } catch (err) {
        setSnapTradeFeedback(err.message, "err");
        showToast(err.message, "err", 5000);
      }
    };

    const stConnBtn = document.getElementById("st-connect-btn");
    const stConnAnyBtn = document.getElementById("st-connect-any-btn");
    if (stConnBtn) stConnBtn.addEventListener("click", () => openConnectPortal("FIDELITY"));
    if (stConnAnyBtn) stConnAnyBtn.addEventListener("click", () => openConnectPortal(""));
    document.querySelectorAll(".st-quick-broker").forEach((btn) => {
      btn.addEventListener("click", () => openConnectPortal(btn.dataset.broker || ""));
    });

    const stSyncBtn = document.getElementById("st-sync-now-btn");
    if (stSyncBtn) stSyncBtn.addEventListener("click", () => runSnapTradeSyncUI());

    const stOpenCsvBtn = document.getElementById("st-open-csv-tab-btn");
    if (stOpenCsvBtn) {
      stOpenCsvBtn.addEventListener("click", () => {
        switchSyncModalTab("files");
        renderSyncModalState();
      });
    }

    const fmtIntervalLabel = (mins) => {
      if (!mins || mins <= 0) return "manual only";
      if (mins >= 60 && mins % 60 === 0) {
        const hrs = mins / 60;
        return `every ${hrs} hour${hrs === 1 ? "" : "s"}`;
      }
      return `every ${mins} min`;
    };

    const stAutoOpenSel = document.getElementById("st-auto-open-interval");
    const stAutoClosedSel = document.getElementById("st-auto-closed-interval");
    const bindAutoInterval = (sel, field, label) => {
      if (!sel) return;
      sel.addEventListener("change", async () => {
        try {
          const mins = Number(sel.value || 0);
          await saveSnapTradeConfig({ [field]: mins });
          showToast(`Auto-sync (${label}) set to ${fmtIntervalLabel(mins)}`, "info");
          renderSyncModalState();
        } catch (err) {
          showToast(err.message, "err");
        }
      });
    };
    bindAutoInterval(stAutoOpenSel, "autoSyncMarketOpenMinutes", "US Market Open");
    bindAutoInterval(stAutoClosedSel, "autoSyncMarketClosedMinutes", "Market Closed");

    const stExtAutoSel = document.getElementById("st-ext-autosync-interval");
    if (stExtAutoSel) {
      stExtAutoSel.addEventListener("change", async () => {
        try {
          const mins = Number(stExtAutoSel.value || 0);
          await saveExtQuoteConfig(mins);
          showToast(
            mins > 0
              ? `Extended-hours quote auto-sync set to ${fmtIntervalLabel(mins)}`
              : "Extended-hours quote auto-sync set to manual only",
            "ok",
            3400
          );
          renderSyncModalState();
        } catch (err) {
          showToast(err.message, "err", 4500);
        }
      });
    }

    const stDiscBtn = document.getElementById("st-disconnect-btn");
    if (stDiscBtn) {
      stDiscBtn.addEventListener("click", async () => {
        const yes = await askConfirm(
          "Clear SnapTrade API Credentials?",
          "Removes local snaptrade_config.json keys. Your already-synced portfolio data in vault.json stays intact."
        );
        if (!yes) return;
        await disconnectSnapTrade();
        document.getElementById("st-client-id").value = "";
        document.getElementById("st-consumer-key").value = "";
        setSnapTradeFeedback("SnapTrade credentials cleared from local disk.", "ok");
        renderSyncModalState();
      });
    }

    // Plaid Trial OAuth Form & Actions (Bank of America & Retail Banks)
    const plForm = document.getElementById("pl-config-form");
    if (plForm) {
      plForm.addEventListener("submit", async (e) => {
        e.preventDefault();
        const saveBtn = document.getElementById("pl-save-btn");
        const env = (document.getElementById("pl-env").value || "production").trim();
        const cid = (document.getElementById("pl-client-id").value || "").trim();
        const sec = (document.getElementById("pl-secret").value || "").trim();
        const autoSyncHours = Number((document.getElementById("pl-auto-hours") || {}).value || 6);

        if (saveBtn) { saveBtn.disabled = true; saveBtn.textContent = "Verifying..."; }
        try {
          const pl = await savePlaidConfig({
            env,
            clientId: cid,
            secret: sec || undefined,
            autoSyncHours,
          });
          document.getElementById("pl-secret").value = "";
          const hint = pl.linkedItemsCount > 0
            ? ` ${pl.linkedItemsCount} linked bank(s) ready — click "Sync Plaid Accounts Now" in Step 3.`
            : ` Now click Step 2 ("Connect Bank of America / Bank") to authorize via Plaid Hosted Link.`;
          setPlaidFeedback(`Plaid ${pl.env === "sandbox" ? "Sandbox" : "Production / Trial"} keys verified & saved locally (0600).${hint}`, "ok");
          showToast("Plaid keys verified & saved locally!", "ok");
        } catch (err) {
          setPlaidFeedback(err.message, "err");
          showToast(err.message, "err", 5200);
        } finally {
          if (saveBtn) { saveBtn.disabled = false; saveBtn.textContent = "Save & Verify Keys"; }
          renderSyncModalState();
        }
      });
    }

    const openPlaidHostedLink = async (relinkItemId = "") => {
      const btn = document.getElementById("pl-connect-btn");
      if (btn && !relinkItemId) btn.disabled = true;
      try {
        const res = await startPlaidHostedLink(relinkItemId);
        setPlaidFeedback("Opened Plaid Hosted Link in a new tab. Complete Bank of America OAuth there — MyNetWorth will automatically detect completion and sync!", "ok");
        window.open(res.hostedLinkUrl, "_blank", "noopener,noreferrer");
      } catch (err) {
        setPlaidFeedback(err.message, "err");
        showToast(err.message, "err", 5500);
      } finally {
        renderSyncModalState();
      }
    };

    const plConnBtn = document.getElementById("pl-connect-btn");
    if (plConnBtn) plConnBtn.addEventListener("click", () => openPlaidHostedLink(""));

    const plPollBtn = document.getElementById("pl-poll-btn");
    if (plPollBtn) {
      plPollBtn.addEventListener("click", async () => {
        plPollBtn.disabled = true;
        try {
          const res = await pollPlaidLinkNow();
          if (res.completed) {
            setPlaidFeedback("Plaid connection detected! Pulling Bank of America balances & transactions in the background…", "ok");
            showToast("Plaid bank linked! Syncing transactions now…", "ok", 4800);
          } else {
            setPlaidFeedback("Still waiting for Plaid Hosted Link completion — finish logging in on the Plaid tab, then click again.", "ok");
          }
        } catch (err) {
          setPlaidFeedback(err.message, "err");
          showToast(err.message, "err", 5000);
        } finally {
          plPollBtn.disabled = false;
          renderSyncModalState();
        }
      });
    }

    const plSyncBtn = document.getElementById("pl-sync-now-btn");
    const plFullSyncBtn = document.getElementById("pl-full-sync-btn");
    if (plSyncBtn) plSyncBtn.addEventListener("click", () => runPlaidSyncUI(false));
    if (plFullSyncBtn) plFullSyncBtn.addEventListener("click", () => runPlaidSyncUI(true));

    const plAutoSel = document.getElementById("pl-auto-hours");
    if (plAutoSel) {
      plAutoSel.addEventListener("change", async () => {
        try {
          const hrs = Number(plAutoSel.value || 0);
          await savePlaidConfig({ autoSyncHours: hrs });
          showToast(hrs > 0 ? `Plaid auto-sync set to every ${hrs} hours` : "Plaid auto-sync set to manual only", "info");
          renderSyncModalState();
        } catch (err) {
          showToast(err.message, "err");
        }
      });
    }

    const plDiscBtn = document.getElementById("pl-disconnect-btn");
    if (plDiscBtn) {
      plDiscBtn.addEventListener("click", async () => {
        const yes = await askConfirm(
          "Clear Plaid API Credentials?",
          "Removes local plaid_config.json keys and linked Plaid tokens. Your already-synced accounts & transactions in vault.json stay intact."
        );
        if (!yes) return;
        await disconnectPlaid();
        document.getElementById("pl-client-id").value = "";
        document.getElementById("pl-secret").value = "";
        setPlaidFeedback("Plaid credentials cleared from local disk.", "ok");
        renderSyncModalState();
      });
    }

    // Delegated Re-link / Unlink handlers for linked Plaid items
    const plItemsEl = document.getElementById("pl-items-list");
    if (plItemsEl) {
      plItemsEl.addEventListener("click", async (e) => {
        const relinkBtn = e.target.closest("[data-pl-relink]");
        if (relinkBtn) {
          await openPlaidHostedLink(relinkBtn.dataset.plRelink || "");
          return;
        }
        const rmBtn = e.target.closest("[data-pl-remove]");
        if (rmBtn) {
          const iid = rmBtn.dataset.plRemove || "";
          const inm = rmBtn.dataset.plName || "this institution";
          const yes = await askConfirm(
            `Unlink ${inm} from Plaid?`,
            `Revokes the Plaid access token for ${inm}. Your already-synced transactions and balances in vault.json remain untouched.`
          );
          if (!yes) return;
          try {
            await removePlaidItem(iid);
            setPlaidFeedback(`Unlinked ${inm} from Plaid.`, "ok");
            showToast(`Unlinked ${inm}`, "info");
          } catch (err) {
            setPlaidFeedback(err.message, "err");
            showToast(err.message, "err", 4800);
          } finally {
            renderSyncModalState();
          }
        }
      });
    }

    // Direct Home Wi-Fi Encrypted LAN Sync Form & Actions
    const wfForm = document.getElementById("wf-config-form");
    if (wfForm) {
      wfForm.addEventListener("submit", async (e) => {
        e.preventDefault();
        const saveBtn = document.getElementById("wf-save-btn");
        const deviceName = (document.getElementById("wf-device-name").value || "").trim();
        const port = Number(document.getElementById("wf-port").value || 8785);
        const pass = document.getElementById("wf-passphrase").value || "";
        const hostEnabled = Boolean((document.getElementById("wf-host-enabled") || {}).checked);
        const syncOnEdit = Boolean((document.getElementById("wf-sync-on-edit") || {}).checked);
        const syncConfigs = Boolean((document.getElementById("wf-sync-configs") || {}).checked);
        const autoMins = Number((document.getElementById("wf-auto-minutes") || {}).value || 15);
        const peerRaw = (document.getElementById("wf-peer-url").value || "").trim();
        if (saveBtn) { saveBtn.disabled = true; saveBtn.textContent = nwTr("Saving…"); }
        try {
          const wf = await saveWifiSyncConfig({
            deviceName: deviceName || undefined,
            port,
            passphrase: pass || undefined,
            hostEnabled,
            syncOnEdit,
            syncConfigs,
            autoSyncMinutes: autoMins,
            peerUrl: peerRaw || undefined,
          });
          document.getElementById("wf-passphrase").value = "";
          if (wf.hostError) {
            setWifiSyncFeedback(wf.hostError, "err");
            showToast(wf.hostError, "err", 5200);
          } else {
            const hint = wf.hostListening
              ? ` Listening on ${(wf.lanUrls && wf.lanUrls[0]) || `port ${wf.port}`}. Pair from your other device using Scan Home Wi-Fi or Copy Pairing Code.`
              : (wf.peerReady ? ' Peer ready — click "Sync over Home Wi-Fi Now"!' : " Settings saved locally (0600).");
            setWifiSyncFeedback(`Home Wi-Fi Sync saved.${hint}`, "ok");
            showToast("Home Wi-Fi Sync settings saved!", "ok");
          }
        } catch (err) {
          setWifiSyncFeedback(err.message, "err");
          showToast(err.message, "err", 5200);
        } finally {
          if (saveBtn) { saveBtn.disabled = false; saveBtn.textContent = nwTr("Save Wi-Fi Sync Settings"); }
          renderSyncModalState();
        }
      });
    }

    const wfGenBtn = document.getElementById("wf-gen-key-btn");
    if (wfGenBtn) {
      wfGenBtn.addEventListener("click", async () => {
        try {
          const key = await generateWifiSyncKey();
          const inp = document.getElementById("wf-passphrase");
          if (inp && key) {
            inp.type = "text";
            inp.value = key;
            inp.select();
          }
          setWifiSyncFeedback("Generated a strong pairing key — click 'Save Wi-Fi Sync Settings' to activate it, then copy the Pairing Code to your other device.", "ok");
        } catch (err) {
          setWifiSyncFeedback(err.message, "err");
          showToast(err.message, "err", 5200);
        }
      });
    }

    const wfCopyPairBtn = document.getElementById("wf-copy-pairing-btn");
    if (wfCopyPairBtn) {
      wfCopyPairBtn.addEventListener("click", async () => {
        try {
          const info = await fetchWifiPairingCode();
          const preview = document.getElementById("wf-pairing-preview");
          if (preview) {
            preview.hidden = false;
            preview.value = info.pairingCode || "";
            preview.select();
          }
          if (navigator.clipboard && navigator.clipboard.writeText && info.pairingCode) {
            await navigator.clipboard.writeText(info.pairingCode).catch(() => {});
          }
          showToast("Copied Home Wi-Fi Pairing Code (paste into Step 2 on your other device)", "ok", 4200);
        } catch (err) {
          setWifiSyncFeedback(err.message, "err");
          showToast(err.message, "err", 4800);
        }
      });
    }

    const wfCopyAddrBtn = document.getElementById("wf-copy-addr-btn");
    if (wfCopyAddrBtn) {
      wfCopyAddrBtn.addEventListener("click", async () => {
        const wf = APP.wifiSync || {};
        const addr = (wf.lanUrls && wf.lanUrls[0]) || "";
        if (!addr) return;
        if (navigator.clipboard && navigator.clipboard.writeText) {
          await navigator.clipboard.writeText(addr).catch(() => {});
        }
        showToast(`Copied LAN address: ${addr}`, "ok", 3000);
      });
    }

    const wfDiscoverBtn = document.getElementById("wf-discover-btn");
    const wfDiscList = document.getElementById("wf-discovered-list");
    if (wfDiscoverBtn) {
      wfDiscoverBtn.addEventListener("click", async () => {
        wfDiscoverBtn.disabled = true;
        wfDiscoverBtn.textContent = nwTr("Scanning Wi-Fi…");
        try {
          const peers = await discoverWifiPeers();
          if (wfDiscList) {
            clearEl(wfDiscList);
            if (!peers.length) {
              setWifiSyncFeedback("No MyNetWorth peers answered LAN broadcast. Make sure Host mode is enabled on your Desktop/peer on the same Wi-Fi, or paste its LAN IP:Port / Pairing Code manually.", "ok");
            } else {
              for (const pr of peers) {
                wfDiscList.appendChild(el("div", { class: "pl-item-row" }, [
                  el("div", { class: "pl-item-info" }, [
                    el("span", { class: "pl-item-name", text: pr.deviceName || pr.ip }),
                    el("span", { class: "pl-item-meta mono", text: `${pr.url} • ${pr.platform || "desktop"}` }),
                  ]),
                  el("div", { class: "pl-item-actions" }, [
                    el("button", {
                      type: "button",
                      class: "btn-primary btn-sm",
                      "data-wf-select-url": pr.url,
                      "data-wf-select-name": pr.deviceName || pr.ip,
                      text: nwTr("Select"),
                    }),
                  ]),
                ]));
              }
              setWifiSyncFeedback(`Found ${peers.length} MyNetWorth device(s) on your home Wi-Fi! Click Select to pair.`, "ok");
            }
          }
        } catch (err) {
          setWifiSyncFeedback(err.message, "err");
          showToast(err.message, "err", 5000);
        } finally {
          wfDiscoverBtn.disabled = false;
          wfDiscoverBtn.textContent = nwTr("Scan Home Wi-Fi");
        }
      });
    }

    if (wfDiscList) {
      wfDiscList.addEventListener("click", async (e) => {
        const selBtn = e.target.closest("[data-wf-select-url]");
        if (!selBtn) return;
        const url = selBtn.dataset.wfSelectUrl || "";
        const nm = selBtn.dataset.wfSelectName || url;
        const inp = document.getElementById("wf-peer-url");
        if (inp) inp.value = url;
        try {
          await saveWifiSyncConfig({ peerUrl: url });
          setWifiSyncFeedback(`Paired with ${nm} (${url}). Make sure both devices share the same Pairing Passphrase, then click 'Sync over Home Wi-Fi Now'!`, "ok");
          showToast(`Selected peer: ${nm}`, "ok");
        } catch (err) {
          setWifiSyncFeedback(err.message, "err");
          showToast(err.message, "err", 4800);
        } finally {
          renderSyncModalState();
        }
      });
    }

    const wfSavePeerBtn = document.getElementById("wf-save-peer-btn");
    if (wfSavePeerBtn) {
      wfSavePeerBtn.addEventListener("click", async () => {
        const raw = (document.getElementById("wf-peer-url").value || "").trim();
        if (!raw) {
          setWifiSyncFeedback("Enter a peer LAN address (e.g. 192.168.1.42:8785) or paste a mnw-wifi:// Pairing Code.", "err");
          return;
        }
        wfSavePeerBtn.disabled = true;
        try {
          const wf = await saveWifiSyncConfig({ peerUrl: raw });
          if (wf.peerUrl) document.getElementById("wf-peer-url").value = wf.peerUrl;
          const pwNote = raw.toLowerCase().startsWith("mnw-wifi://") ? " (Pairing Passphrase imported automatically!)" : "";
          setWifiSyncFeedback(`Peer saved: ${wf.peerUrl}${pwNote}. Click 'Sync over Home Wi-Fi Now' to merge!`, "ok");
          showToast(`Home Wi-Fi peer saved: ${wf.peerUrl}`, "ok");
        } catch (err) {
          setWifiSyncFeedback(err.message, "err");
          showToast(err.message, "err", 5000);
        } finally {
          wfSavePeerBtn.disabled = false;
          renderSyncModalState();
        }
      });
    }

    const wfPingBtn = document.getElementById("wf-ping-btn");
    if (wfPingBtn) {
      wfPingBtn.addEventListener("click", async () => {
        const raw = (document.getElementById("wf-peer-url").value || "").trim();
        wfPingBtn.disabled = true;
        try {
          const res = await pingWifiPeer(raw);
          setWifiSyncFeedback(`Connected to ${res.deviceName} (${res.peerUrl}) on Home Wi-Fi!`, "ok");
          showToast(`Reachable: ${res.deviceName}`, "ok");
        } catch (err) {
          setWifiSyncFeedback(err.message, "err");
          showToast(err.message, "err", 5200);
        } finally {
          wfPingBtn.disabled = false;
          renderSyncModalState();
        }
      });
    }

    const wfSyncBtn = document.getElementById("wf-sync-now-btn");
    if (wfSyncBtn) wfSyncBtn.addEventListener("click", () => runWifiSyncUI());

    const wfAutoSel = document.getElementById("wf-auto-minutes");
    if (wfAutoSel) {
      wfAutoSel.addEventListener("change", async () => {
        try {
          const mins = Number(wfAutoSel.value || 0);
          await saveWifiSyncConfig({ autoSyncMinutes: mins });
          showToast(`Home Wi-Fi auto-sync set to ${fmtIntervalLabel(mins)}`, "info");
          renderSyncModalState();
        } catch (err) {
          showToast(err.message, "err");
        }
      });
    }

    const wfDiscBtn = document.getElementById("wf-disconnect-btn");
    if (wfDiscBtn) {
      wfDiscBtn.addEventListener("click", async () => {
        const yes = await askConfirm(
          "Reset & Disable Home Wi-Fi Sync?",
          "Stops the local LAN sync listener and removes local wifi_sync_config.json settings and pairing key. Your local vault.json remains untouched."
        );
        if (!yes) return;
        await disconnectWifiSync();
        document.getElementById("wf-passphrase").value = "";
        document.getElementById("wf-peer-url").value = "";
        const preview = document.getElementById("wf-pairing-preview");
        if (preview) { preview.value = ""; preview.hidden = true; }
        if (wfDiscList) clearEl(wfDiscList);
        setWifiSyncFeedback("Home Wi-Fi Sync disabled and local pairing config cleared.", "ok");
        renderSyncModalState();
      });
    }

    // Encrypted GitHub Private Repository Sync Form & Actions
    const submitGitHubConfig = async (createIfMissing = false) => {
      const saveBtn = document.getElementById("gh-save-btn");
      const createBtn = document.getElementById("gh-create-repo-btn");
      const repo = (document.getElementById("gh-repo").value || "").trim();
      const branch = (document.getElementById("gh-branch").value || "main").trim();
      const filePath = (document.getElementById("gh-file-path").value || "mynetworth_vault.enc").trim();
      const token = (document.getElementById("gh-token").value || "").trim();
      const pass = document.getElementById("gh-passphrase").value || "";
      const syncOnEdit = Boolean((document.getElementById("gh-sync-on-edit") || {}).checked);
      const syncConfigs = Boolean((document.getElementById("gh-sync-configs") || {}).checked);
      const autoMins = Number((document.getElementById("gh-auto-minutes") || {}).value || 15);
      if (saveBtn) { saveBtn.disabled = true; saveBtn.textContent = nwTr("Verifying..."); }
      if (createBtn) createBtn.disabled = true;
      try {
        const gh = await saveGitHubSyncConfig({
          repo,
          branch,
          filePath,
          token: token || undefined,
          passphrase: pass || undefined,
          syncOnEdit,
          syncConfigs,
          autoSyncMinutes: autoMins,
          createIfMissing: Boolean(createIfMissing),
        });
        document.getElementById("gh-token").value = "";
        document.getElementById("gh-passphrase").value = "";
        const createdNote = gh.createdRepo ? ` Created private repo ${gh.fullRepo}!` : ` Verified private repo ${gh.fullRepo}.`;
        let hint;
        if (!gh.ready) {
          hint = " Set an Encryption Passphrase to start syncing.";
        } else if (gh.remoteExists && gh.localIsEmptyOrDemo) {
          hint = ' Existing encrypted vault found on GitHub! Click "Use GitHub Data (Override Local)" (or "Sync with GitHub Now") — local sample data will NOT overwrite GitHub.';
        } else if (gh.remoteExists) {
          hint = ' Existing encrypted vault found on GitHub! Click "Sync with GitHub Now" to merge both devices, or "Use GitHub Data (Override Local)" to replace all local data & settings with GitHub.';
        } else {
          hint = ' Click "Sync with GitHub Now" in Step 2!';
        }
        setGitHubSyncFeedback(`GitHub Sync saved locally (0600).${createdNote}${hint}`, "ok");
        showToast(gh.createdRepo ? `Created private GitHub repo ${gh.fullRepo}!` : `Verified private GitHub repo ${gh.fullRepo}!`, "ok");
      } catch (err) {
        setGitHubSyncFeedback(err.message, "err");
        showToast(err.message, "err", 5500);
      } finally {
        if (saveBtn) { saveBtn.disabled = false; saveBtn.textContent = nwTr("Save & Verify Repo"); }
        if (createBtn) createBtn.disabled = false;
        renderSyncModalState();
      }
    };

    const ghForm = document.getElementById("gh-config-form");
    if (ghForm) {
      ghForm.addEventListener("submit", async (e) => {
        e.preventDefault();
        await submitGitHubConfig(false);
      });
    }

    const ghCreateRepoBtn = document.getElementById("gh-create-repo-btn");
    if (ghCreateRepoBtn) {
      ghCreateRepoBtn.addEventListener("click", async () => {
        await submitGitHubConfig(true);
      });
    }

    const ghSyncBtn = document.getElementById("gh-sync-now-btn");
    if (ghSyncBtn) ghSyncBtn.addEventListener("click", () => runGitHubSyncUI(true, "merge"));

    const ghPullOverrideBtn = document.getElementById("gh-pull-override-btn");
    if (ghPullOverrideBtn) {
      ghPullOverrideBtn.addEventListener("click", async () => {
        const gh = APP.githubSync || {};
        const isFresh = Boolean(gh.localIsEmptyOrDemo || (APP.vault && APP.vault.isDemo));
        const yes = await askConfirm(
          "Replace all local data & settings with GitHub?",
          isFresh
            ? "Downloads and decrypts your GitHub vault and replaces local sample data & default settings (plus synced API keys if enabled). Your GitHub repository is NOT modified."
            : "Downloads and decrypts your GitHub vault and completely overrides all local accounts, history, settings (and synced API keys if enabled). Your GitHub repository is NOT modified. A local safety backup is saved in backups/ first."
        );
        if (!yes) return;
        await runGitHubSyncUI(true, "pull_override");
      });
    }

    const ghAutoSel = document.getElementById("gh-auto-minutes");
    if (ghAutoSel) {
      ghAutoSel.addEventListener("change", async () => {
        try {
          const mins = Number(ghAutoSel.value || 0);
          await saveGitHubSyncConfig({ autoSyncMinutes: mins });
          showToast(`GitHub auto-sync set to ${fmtIntervalLabel(mins)}`, "info");
          renderSyncModalState();
        } catch (err) {
          showToast(err.message, "err");
        }
      });
    }

    const ghDiscBtn = document.getElementById("gh-disconnect-btn");
    if (ghDiscBtn) {
      ghDiscBtn.addEventListener("click", async () => {
        const yes = await askConfirm(
          "Disconnect GitHub Encrypted Sync?",
          "Removes local github_sync_config.json token and passphrase. Your local vault.json and private GitHub repository stay untouched."
        );
        if (!yes) return;
        await disconnectGitHubSync(false);
        document.getElementById("gh-repo").value = "";
        document.getElementById("gh-token").value = "";
        document.getElementById("gh-passphrase").value = "";
        setGitHubSyncFeedback("Disconnected GitHub Sync locally.", "ok");
        renderSyncModalState();
      });
    }

    const ghDelRemBtn = document.getElementById("gh-delete-remote-btn");
    if (ghDelRemBtn) {
      ghDelRemBtn.addEventListener("click", async () => {
        const yes = await askConfirm(
          "Delete Encrypted Sync File from GitHub?",
          "Commits a deletion of the encrypted vault file in your private GitHub repo and disconnects this device. Your local vault.json stays intact."
        );
        if (!yes) return;
        try {
          await disconnectGitHubSync(true);
          document.getElementById("gh-repo").value = "";
          document.getElementById("gh-token").value = "";
          document.getElementById("gh-passphrase").value = "";
          setGitHubSyncFeedback("Deleted remote encrypted file on GitHub and disconnected locally.", "ok");
          showToast("Deleted remote GitHub vault file & disconnected", "info");
        } catch (err) {
          setGitHubSyncFeedback(err.message, "err");
          showToast(err.message, "err", 5200);
        } finally {
          renderSyncModalState();
        }
      });
    }

    // Encrypted Google Drive Cloud Sync Form & Actions
    const gdForm = document.getElementById("gd-config-form");
    if (gdForm) {
      gdForm.addEventListener("submit", async (e) => {
        e.preventDefault();
        const saveBtn = document.getElementById("gd-save-btn");
        const cid = (document.getElementById("gd-client-id").value || "").trim();
        const csec = (document.getElementById("gd-client-secret").value || "").trim();
        const pass = (document.getElementById("gd-passphrase").value || "");
        const syncOnEdit = Boolean((document.getElementById("gd-sync-on-edit") || {}).checked);
        const syncConfigs = Boolean((document.getElementById("gd-sync-configs") || {}).checked);
        const autoMins = Number((document.getElementById("gd-auto-minutes") || {}).value || 15);
        if (saveBtn) { saveBtn.disabled = true; saveBtn.textContent = nwTr("Saving…"); }
        try {
          const gd = await saveGDriveConfig({
            clientId: cid,
            clientSecret: csec || undefined,
            passphrase: pass || undefined,
            syncOnEdit,
            syncConfigs,
            autoSyncMinutes: autoMins,
          });
          document.getElementById("gd-client-secret").value = "";
          document.getElementById("gd-passphrase").value = "";
          const hint = gd.ready
            ? ' Ready to sync — click "Sync with Google Drive Now" in Step 3!'
            : (gd.connected ? " Set an Encryption Passphrase to start syncing." : ' Now click Step 2 ("Sign in with Google") to link your Google Drive App Data folder.');
          setGDriveFeedback(`Cloud Sync settings saved locally (0600).${hint}`, "ok");
          showToast("Cloud Sync settings saved locally!", "ok");
        } catch (err) {
          setGDriveFeedback(err.message, "err");
          showToast(err.message, "err", 5200);
        } finally {
          if (saveBtn) { saveBtn.disabled = false; saveBtn.textContent = nwTr("Save Cloud Sync Settings"); }
          renderSyncModalState();
        }
      });
    }

    const gdSignInBtn = document.getElementById("gd-signin-btn");
    if (gdSignInBtn) {
      gdSignInBtn.addEventListener("click", async () => {
        gdSignInBtn.disabled = true;
        try {
          const res = await startGDriveOAuth();
          setGDriveFeedback("Opened Google Sign-In in a new tab. Approve access to MyNetWorth's hidden App Data folder — sync will start automatically once connected.", "ok");
          window.open(res.authUrl, "_blank", "noopener,noreferrer");
        } catch (err) {
          setGDriveFeedback(err.message, "err");
          showToast(err.message, "err", 5200);
        } finally {
          renderSyncModalState();
        }
      });
    }

    const gdManualBtn = document.getElementById("gd-manual-code-btn");
    const gdManualIn = document.getElementById("gd-manual-code-input");
    if (gdManualBtn && gdManualIn) {
      gdManualBtn.addEventListener("click", async () => {
        const rawCode = (gdManualIn.value || "").trim();
        if (!rawCode) {
          setGDriveFeedback("Paste the Google authorization code or full callback URL first.", "err");
          return;
        }
        gdManualBtn.disabled = true;
        try {
          const gd = await exchangeGDriveManualCode(rawCode);
          gdManualIn.value = "";
          const em = gd.userEmail ? ` (${gd.userEmail})` : "";
          setGDriveFeedback(`Google Drive connected${em}!`, "ok");
          showToast(`Google Drive connected${em}!`, "ok");
        } catch (err) {
          setGDriveFeedback(err.message, "err");
          showToast(err.message, "err", 5200);
        } finally {
          gdManualBtn.disabled = false;
          renderSyncModalState();
        }
      });
    }

    const gdSyncBtn = document.getElementById("gd-sync-now-btn");
    if (gdSyncBtn) gdSyncBtn.addEventListener("click", () => runGDriveSyncUI(true));

    const gdAutoSel = document.getElementById("gd-auto-minutes");
    if (gdAutoSel) {
      gdAutoSel.addEventListener("change", async () => {
        try {
          const mins = Number(gdAutoSel.value || 0);
          await saveGDriveConfig({ autoSyncMinutes: mins });
          showToast(`Cloud auto-sync set to ${fmtIntervalLabel(mins)}`, "info");
          renderSyncModalState();
        } catch (err) {
          showToast(err.message, "err");
        }
      });
    }

    const gdDiscBtn = document.getElementById("gd-disconnect-btn");
    if (gdDiscBtn) {
      gdDiscBtn.addEventListener("click", async () => {
        const yes = await askConfirm(
          "Disconnect Google Drive Cloud Sync?",
          "Removes local gdrive_sync_config.json tokens and passphrase. Your local vault.json and any encrypted file on Google Drive remain untouched."
        );
        if (!yes) return;
        await disconnectGDrive(false);
        document.getElementById("gd-client-id").value = "";
        document.getElementById("gd-client-secret").value = "";
        document.getElementById("gd-passphrase").value = "";
        setGDriveFeedback("Disconnected Google Drive Cloud Sync locally.", "ok");
        renderSyncModalState();
      });
    }

    const gdDelRemBtn = document.getElementById("gd-delete-remote-btn");
    if (gdDelRemBtn) {
      gdDelRemBtn.addEventListener("click", async () => {
        const yes = await askConfirm(
          "Delete Encrypted Cloud Vault from Google Drive?",
          "Permanently deletes mynetworth_vault.enc from your Google Drive App Data folder and disconnects this device. Your local vault.json stays intact."
        );
        if (!yes) return;
        try {
          await disconnectGDrive(true);
          document.getElementById("gd-client-id").value = "";
          document.getElementById("gd-client-secret").value = "";
          document.getElementById("gd-passphrase").value = "";
          setGDriveFeedback("Deleted cloud copy on Google Drive and disconnected locally.", "ok");
          showToast("Deleted cloud copy & disconnected Google Drive", "info");
        } catch (err) {
          setGDriveFeedback(err.message, "err");
          showToast(err.message, "err", 5200);
        } finally {
          renderSyncModalState();
        }
      });
    }

    // Empty-state sample data CTA
    const emptyDemoBtn = document.getElementById("empty-demo-btn");
    if (emptyDemoBtn) emptyDemoBtn.addEventListener("click", () => loadSamplePortfolio());

    // Drag & drop + file picker
    const dz = document.getElementById("file-dropzone");
    const fileIn = document.getElementById("file-input");
    const chooseBtn = document.getElementById("btn-choose-files");

    if (chooseBtn && fileIn) {
      chooseBtn.addEventListener("click", (e) => {
        e.stopPropagation();
        fileIn.click();
      });
    }
    if (dz && fileIn) {
      dz.addEventListener("click", () => fileIn.click());
      dz.addEventListener("keydown", (e) => {
        if (e.key === "Enter" || e.key === " ") { e.preventDefault(); fileIn.click(); }
      });
      dz.addEventListener("dragover", (e) => {
        e.preventDefault();
        dz.classList.add("drag-over");
      });
      dz.addEventListener("dragleave", () => dz.classList.remove("drag-over"));
      dz.addEventListener("drop", async (e) => {
        e.preventDefault();
        dz.classList.remove("drag-over");
        if (e.dataTransfer && e.dataTransfer.files && e.dataTransfer.files.length) {
          await handleFilesBatch(e.dataTransfer.files);
        }
      });
      fileIn.addEventListener("change", async () => {
        if (fileIn.files && fileIn.files.length) {
          await handleFilesBatch(fileIn.files);
          fileIn.value = "";
        }
      });
    }

    // Also allow dropping CSV/PDF anywhere on the dashboard window!
    window.addEventListener("dragover", (e) => e.preventDefault());
    window.addEventListener("drop", async (e) => {
      if (e.defaultPrevented) return;
      e.preventDefault();
      if (e.dataTransfer && e.dataTransfer.files && e.dataTransfer.files.length) {
        const hasSupported = Array.from(e.dataTransfer.files).some((f) => /\.(csv|pdf)$/i.test(f.name));
        if (hasSupported) await handleFilesBatch(e.dataTransfer.files);
      }
    });

    // Watcher controls
    const chkDl = document.getElementById("chk-watch-downloads");
    if (chkDl) {
      chkDl.addEventListener("change", async () => {
        try {
          await updateWatcherConfig(chkDl.checked);
          renderSyncModalState();
          showToast(chkDl.checked ? "Now watching ~/Downloads for brokerage & Empower exports" : "Stopped watching ~/Downloads", "ok");
        } catch (err) {
          chkDl.checked = !chkDl.checked;
          showToast(err.message, "err");
        }
      });
    }

    const doScan = async () => {
      if (!APP.serverMode) {
        openModal("sync-modal");
        return;
      }
      try {
        const scan = await triggerWatcherScan(false);
        renderSyncModalState();
        const cnt = (scan && scan.ingested && scan.ingested.length) || 0;
        const errs = (scan && scan.errors && scan.errors.length) || 0;
        if (cnt > 0) showToast(`Auto-ingested ${cnt} file${cnt === 1 ? "" : "s"}`, "ok");
        else if (errs > 0) showToast(`Scan completed with ${errs} parse warning(s)`, "err");
        else showToast(`Scanned ${scan ? scan.scanned : 0} file(s) — already up to date`, "info");
      } catch (err) {
        showToast(err.message, "err");
      }
    };

    const scanNowBtn = document.getElementById("btn-scan-now");
    const railScanBtn = document.getElementById("rail-scan-btn");
    if (scanNowBtn) scanNowBtn.addEventListener("click", doScan);
    if (railScanBtn) railScanBtn.addEventListener("click", doScan);

    // Vault tools
    const demoBtn = document.getElementById("btn-load-demo");
    if (demoBtn) demoBtn.addEventListener("click", () => loadSamplePortfolio());

    const expBtn = document.getElementById("btn-export-vault");
    if (expBtn) {
      expBtn.addEventListener("click", () => {
        const filename = `mynetworth_vault_${todayIso()}.json`;
        const jsonStr = JSON.stringify(APP.vault, null, 2);
        if (typeof window !== "undefined" && window.MyNetWorthAndroid && typeof window.MyNetWorthAndroid.saveFile === "function") {
          window.MyNetWorthAndroid.saveFile(filename, "application/json", jsonStr, false);
          return;
        }
        const blob = new Blob([jsonStr], { type: "application/json" });
        const url = URL.createObjectURL(blob);
        const a = el("a", { href: url, download: filename });
        document.body.appendChild(a);
        a.click();
        a.remove();
        setTimeout(() => URL.revokeObjectURL(url), 1000);
        showToast("Exported vault JSON backup", "ok");
      });
    }

    const expFullBtn = document.getElementById("btn-export-full-backup");
    if (expFullBtn) {
      expFullBtn.addEventListener("click", async () => {
        if (!APP.serverMode) return;
        expFullBtn.disabled = true;
        try {
          const resp = await fetch("/api/backup/export", { method: "POST" });
          const data = await resp.json();
          if (!resp.ok || !data.ok || !data.backup) {
            throw new Error(data.error || "Failed to export full backup.");
          }
          const filename = `mynetworth_full_backup_${todayIso()}.json`;
          const jsonStr = JSON.stringify(data.backup, null, 2);
          if (typeof window !== "undefined" && window.MyNetWorthAndroid && typeof window.MyNetWorthAndroid.saveFile === "function") {
            window.MyNetWorthAndroid.saveFile(filename, "application/json", jsonStr, false);
            showToast("Keep this full backup file private — it includes your SnapTrade & Plaid keys.", "info", 5500);
            return;
          }
          const blob = new Blob([jsonStr], { type: "application/json" });
          const url = URL.createObjectURL(blob);
          const a = el("a", { href: url, download: filename });
          document.body.appendChild(a);
          a.click();
          a.remove();
          setTimeout(() => URL.revokeObjectURL(url), 1000);
          showToast("Exported full backup (Data + Sync Keys) — keep this file private!", "ok", 5200);
        } catch (err) {
          showToast(err.message || "Full backup export failed", "err", 4800);
        } finally {
          expFullBtn.disabled = false;
        }
      });
    }

    const impVaultBtn = document.getElementById("btn-import-vault");
    const impVaultIn = document.getElementById("vault-file-input");
    if (impVaultBtn && impVaultIn) {
      impVaultBtn.addEventListener("click", () => impVaultIn.click());
      impVaultIn.addEventListener("change", async () => {
        const f = impVaultIn.files && impVaultIn.files[0];
        if (!f) return;
        try {
          const parsed = JSON.parse(await f.text());
          if (!parsed || typeof parsed !== "object") {
            throw new Error("Invalid backup JSON file.");
          }
          const isFullBundle = parsed.bundleType === "mynetworth_full_backup_v1" || Boolean(parsed.snaptradeConfig || parsed.plaidConfig || parsed.aiConfig || parsed.gdriveConfig || parsed.wifiSyncConfig || parsed.githubSyncConfig);
          if (isFullBundle && APP.serverMode) {
            const resp = await fetch("/api/backup/restore", {
              method: "POST",
              headers: { "Content-Type": "application/json" },
              body: JSON.stringify(parsed),
            });
            const data = await resp.json();
            if (!resp.ok || !data.ok) {
              throw new Error(data.error || "Failed to restore full backup.");
            }
            if (data.vault) {
              const base = createEmptyVault();
              Object.assign(base, data.vault);
              APP.vault = base;
            }
            if (data.rev) APP.serverRev = data.rev;
            if (data.snaptrade) APP.snaptrade = data.snaptrade;
            if (data.plaid) APP.plaid = data.plaid;
            if (data.ai) APP.ai = data.ai;
            if (data.gdrive) APP.gdrive = data.gdrive;
            if (data.wifiSync) APP.wifiSync = data.wifiSync;
            if (data.githubSync) APP.githubSync = data.githubSync;
            APP.scope = { kind: "all", value: "all", label: "All Accounts" };
            notify("vault-import");
            renderSyncModalState();
            const parts = [];
            if (data.restoredVault) parts.push("Vault");
            if (data.restoredSnapTrade) parts.push("SnapTrade");
            if (data.restoredPlaid) parts.push("Plaid");
            if (data.restoredAI) parts.push("AI");
            if (data.restoredGDrive) parts.push("Google Drive");
            if (data.restoredWifiSync) parts.push("Home Wi-Fi Sync");
            if (data.restoredGitHubSync) parts.push("GitHub Sync");
            showToast(`Restored full backup (${parts.join(" + ")}) from ${f.name}`, "ok", 5200);
          } else {
            const vaultObj = (isFullBundle && parsed.vault && typeof parsed.vault === "object") ? parsed.vault : parsed;
            if (!vaultObj || !vaultObj.accounts) {
              throw new Error("Invalid vault JSON file.");
            }
            const base = createEmptyVault();
            Object.assign(base, vaultObj);
            APP.vault = base;
            await persistVault({ replaceFull: true });
            APP.scope = { kind: "all", value: "all", label: "All Accounts" };
            notify("vault-import");
            renderSyncModalState();
            showToast(`Restored vault from ${f.name}`, "ok");
          }
        } catch (err) {
          showToast(err.message, "err", 5200);
        } finally {
          impVaultIn.value = "";
        }
      });
    }

    const clearAcctSel = document.getElementById("clear-acct-select");
    const clearOneBtn = document.getElementById("btn-clear-one-acct");
    if (clearAcctSel && clearOneBtn) {
      clearAcctSel.addEventListener("change", () => {
        clearOneBtn.disabled = !clearAcctSel.value;
      });
      clearOneBtn.addEventListener("click", async () => {
        const aid = clearAcctSel.value;
        if (!aid) return;
        const acct = (APP.vault && APP.vault.accounts && APP.vault.accounts[aid]) || null;
        if (!acct) return;
        const done = await confirmAndClearAccount(acct);
        if (done) clearAcctSel.value = "";
        clearOneBtn.disabled = !clearAcctSel.value;
      });
    }

    const clrBtn = document.getElementById("btn-clear-vault");
    if (clrBtn) {
      clrBtn.addEventListener("click", async () => {
        const yes = await askConfirm(
          "Clear All Portfolio Data?",
          "This removes all imported positions, activity history, balance snapshots, and statement metadata from the local vault."
        );
        if (!yes) return;
        await resetVaultAll();
        renderSyncModalState();
        showToast("Cleared all local portfolio data", "info");
      });
    }
  }

  async function confirmAndClearAccount(acct) {
    if (!acct || !acct.id) return false;
    const aid = acct.id;
    const posCnt = (APP.vault.positions || []).filter((p) => p && p.accountId === aid).length;
    const txCnt = (APP.vault.transactions || []).filter((t) => t && t.accountId === aid).length;
    const bhCnt = (APP.vault.balanceHistory || []).filter((pt) => pt && pt.accountId === aid).length;
    const instTxt = acct.institution ? `${acct.institution} • ` : "";
    const dispName = fmtAccountName(acct);
    const dispNum = fmtAccountNumber(acct.maskedNumber);
    const maskTxt = dispNum ? ` (${dispNum})` : "";
    const yes = await askConfirm(
      `Clear Data for "${dispName}"?`,
      `Removes ${posCnt} holding(s), ${txCnt.toLocaleString("en-US")} activity row(s), and ${bhCnt.toLocaleString("en-US")} balance history point(s) for ${instTxt}${dispName}${maskTxt}. All other accounts remain untouched, and the next Sync will reload fresh data for this blank account.`
    );
    if (!yes) return false;
    try {
      const res = await clearAccountDataUniversal(aid, { removeAccount: false });
      renderSyncModalState();
      const parts = [];
      if (res && res.removedPositions) parts.push(`${res.removedPositions} pos`);
      if (res && res.removedTransactions) parts.push(`${res.removedTransactions.toLocaleString("en-US")} txs`);
      if (res && res.removedBalancePoints) parts.push(`${res.removedBalancePoints.toLocaleString("en-US")} history pts`);
      const detail = parts.length ? ` (${parts.join(", ")})` : "";
      showToast(`Cleared "${dispName}"${detail} — click Sync Accounts to pull fresh data`, "ok", 5200);
      return true;
    } catch (err) {
      showToast(err.message || "Failed to clear account", "err", 4800);
      return false;
    }
  }

  async function loadSamplePortfolio() {
    const savedSettings = Object.assign({}, APP.vault.settings);
    APP.vault = generateDemoFidelityVault();
    APP.vault.settings = Object.assign(APP.vault.settings, savedSettings);
    APP.scope = { kind: "all", value: "all", label: "All Accounts" };
    await persistVault({ replaceFull: true });
    notify("demo");
    renderSyncModalState();
    showToast("Loaded 6-account sample portfolio", "ok");
  }

  function setImportFeedback(msg, kind = "ok") {
    const fb = document.getElementById("import-feedback");
    if (!fb) return;
    if (!msg) { fb.hidden = true; return; }
    fb.hidden = false;
    fb.className = `import-feedback ${kind}`;
    fb.textContent = msg;
  }

  async function handleFilesBatch(fileList) {
    const files = Array.from(fileList || []);
    if (!files.length) return;

    const okMsgs = [];
    const errMsgs = [];
    let startedAsync = false;

    if (!APP.serverMode) {
      APP.importStatus = { importing: true, fileIndex: 0, totalFiles: files.length, filename: files[0].name, message: "Starting import...", percent: 2, lastSummaries: [], lastErrors: [] };
    }

    for (let i = 0; i < files.length; i++) {
      const file = files[i];
      try {
        const summary = await importFileUniversal(file, { fileIndex: i + 1, totalFiles: files.length });
        if (summary && summary.async) {
          startedAsync = true;
        } else if (summary) {
          okMsgs.push(formatImportSummaryLine(summary));
        }
      } catch (err) {
        errMsgs.push(`${file.name}: ${err.message}`);
      }
    }

    renderSyncModalState();
    if (startedAsync) {
      const label = files.length === 1 ? files[0].name : `${files.length} files`;
      showToast(`Background import started (${label}) — UI stays interactive`, "info", 3200);
      if (errMsgs.length) showToast(errMsgs[0], "err", 5200);
      return;
    }

    if (okMsgs.length || errMsgs.length) {
      setImportFeedback([...okMsgs, ...errMsgs].join(" | "), errMsgs.length && !okMsgs.length ? "err" : "ok");
    }
    if (okMsgs.length) showToast(okMsgs[0], "ok", 4800);
    if (errMsgs.length) showToast(errMsgs[0], "err", 5200);
  }

  function setSnapTradeFeedback(msg, kind = "ok") {
    const fb = document.getElementById("st-feedback");
    if (!fb) return;
    if (!msg) { fb.hidden = true; return; }
    fb.hidden = false;
    fb.className = `import-feedback ${kind}`;
    fb.textContent = msg;
  }

  async function runSnapTradeSyncUI() {
    try {
      const res = await syncSnapTradeNow();
      if (res && res.syncing) {
        const msg = (res.snaptrade && res.snaptrade.syncProgress && res.snaptrade.syncProgress.message)
          || "Syncing connected accounts in the background — you can close this modal and keep using the dashboard.";
        setSnapTradeFeedback(msg, "ok");
        showToast("Background account sync started — UI stays interactive", "info", 3200);
      } else if (res && res.summary) {
        const summary = res.summary;
        const msg = `Synced ${summary.accountCount} account(s), ${summary.positionCount} position(s), ${summary.transactionCount} transaction(s).`;
        setSnapTradeFeedback(msg, "ok");
        showToast(msg, "ok", 4500);
      }
    } catch (err) {
      setSnapTradeFeedback(err.message, "err");
      showToast(err.message, "err", 5200);
    } finally {
      renderSyncModalState();
    }
  }

  function setPlaidFeedback(msg, kind = "ok") {
    const fb = document.getElementById("pl-feedback");
    if (!fb) return;
    if (!msg) { fb.hidden = true; return; }
    fb.hidden = false;
    fb.className = `import-feedback ${kind}`;
    fb.textContent = msg;
  }

  async function runPlaidSyncUI(fullResync = false) {
    try {
      const res = await syncPlaidNow(fullResync);
      if (res && res.syncing) {
        const msg = (res.plaid && res.plaid.syncProgress && res.plaid.syncProgress.message)
          || "Syncing Plaid bank accounts in the background — you can close this dialog anytime.";
        setPlaidFeedback(msg, "ok");
        showToast(fullResync ? "Full Plaid history re-sync started in background" : "Background Plaid sync started", "info", 3200);
      } else if (res && res.summary) {
        const s = res.summary;
        const msg = `Plaid synced ${s.accountCount} account(s), ${s.transactionCount} transaction(s).`;
        setPlaidFeedback(msg, "ok");
        showToast(msg, "ok", 4500);
      }
    } catch (err) {
      setPlaidFeedback(err.message, "err");
      showToast(err.message, "err", 5200);
    } finally {
      renderSyncModalState();
    }
  }

  function setWifiSyncFeedback(msg, kind = "ok") {
    const fb = document.getElementById("wf-feedback");
    if (!fb) return;
    if (!msg) { fb.hidden = true; return; }
    fb.hidden = false;
    fb.className = `import-feedback ${kind}`;
    fb.textContent = nwTr(msg);
  }

  async function runWifiSyncUI() {
    try {
      const rawPeer = (document.getElementById("wf-peer-url") || {}).value || "";
      const res = await syncWifiPeerNow(rawPeer.trim());
      if (res && res.syncing) {
        const msg = (res.wifiSync && res.wifiSync.syncProgress && res.wifiSync.syncProgress.message)
          || "Syncing encrypted vault over Home Wi-Fi in the background…";
        setWifiSyncFeedback(msg, "ok");
        showToast("Encrypted Home Wi-Fi Sync started", "info", 2800);
      } else if (res && res.summary) {
        const msg = formatWifiSyncSummary(res.summary);
        setWifiSyncFeedback(msg, "ok");
        showToast(msg, "ok", 4500);
      }
    } catch (err) {
      setWifiSyncFeedback(err.message, "err");
      showToast(err.message, "err", 5500);
    } finally {
      renderSyncModalState();
    }
  }

  function setGitHubSyncFeedback(msg, kind = "ok") {
    const fb = document.getElementById("gh-feedback");
    if (!fb) return;
    if (!msg) { fb.hidden = true; return; }
    fb.hidden = false;
    fb.className = `import-feedback ${kind}`;
    fb.textContent = nwTr(msg);
  }

  async function runGitHubSyncUI(force = false, mode = "merge") {
    try {
      const isOverride = mode === "pull_override";
      const res = await syncGitHubNow(force, mode);
      if (res && res.syncing) {
        const msg = (res.githubSync && res.githubSync.syncProgress && res.githubSync.syncProgress.message)
          || (isOverride
            ? "Pulling GitHub data to override local…"
            : "Syncing encrypted vault with GitHub in the background…");
        setGitHubSyncFeedback(msg, "ok");
        showToast(
          isOverride ? "Pulling GitHub data to override local…" : "Encrypted GitHub Sync started in background",
          "info",
          3000
        );
      } else if (res && res.summary) {
        const msg = formatGitHubSyncSummary(res.summary);
        setGitHubSyncFeedback(msg, "ok");
        showToast(msg, "ok", 4500);
      }
    } catch (err) {
      setGitHubSyncFeedback(err.message, "err");
      showToast(err.message, "err", 5500);
    } finally {
      renderSyncModalState();
    }
  }

  function setGDriveFeedback(msg, kind = "ok") {
    const fb = document.getElementById("gd-feedback");
    if (!fb) return;
    if (!msg) { fb.hidden = true; return; }
    fb.hidden = false;
    fb.className = `import-feedback ${kind}`;
    fb.textContent = nwTr(msg);
  }

  async function runGDriveSyncUI(force = false) {
    try {
      const res = await syncGDriveNow(force);
      if (res && res.syncing) {
        const msg = (res.gdrive && res.gdrive.syncProgress && res.gdrive.syncProgress.message)
          || "Syncing encrypted vault with Google Drive in the background…";
        setGDriveFeedback(msg, "ok");
        showToast("Encrypted Cloud Sync started in background", "info", 3000);
      } else if (res && res.summary) {
        const msg = formatGDriveSyncSummary(res.summary);
        setGDriveFeedback(msg, "ok");
        showToast(msg, "ok", 4500);
      }
    } catch (err) {
      setGDriveFeedback(err.message, "err");
      showToast(err.message, "err", 5500);
    } finally {
      renderSyncModalState();
    }
  }

  function renderSyncModalState() {
    const srvPanel = document.getElementById("watcher-server-panel");
    const standNote = document.getElementById("watcher-standalone-note");
    const pill = document.getElementById("watcher-status-pill");
    const pathEl = document.getElementById("watcher-imports-path");
    const chkDl = document.getElementById("chk-watch-downloads");
    const feedEl = document.getElementById("watcher-feed");
    const histEl = document.getElementById("modal-import-history");

    // Live CSV/PDF Import progress status (mirrors SnapTrade Sync progress UX!)
    const impSt = APP.importStatus || {};
    const isImp = Boolean(impSt.importing);
    const impPct = Math.max(0, Math.min(100, Number(impSt.percent || 0)));
    const filesTabPill = document.getElementById("files-tab-pill");
    const impBadge = document.getElementById("imp-status-badge");
    const impProgWrap = document.getElementById("imp-progress-wrap");
    const impProgMsg = document.getElementById("imp-progress-msg");
    const impProgPct = document.getElementById("imp-progress-pct");
    const impProgFill = document.getElementById("imp-progress-fill");
    const chooseFilesBtn = document.getElementById("btn-choose-files");

    if (filesTabPill) {
      if (isImp) {
        filesTabPill.hidden = false;
        filesTabPill.textContent = impPct > 0 ? `Importing ${impPct}%…` : "Importing…";
        filesTabPill.classList.remove("active");
        filesTabPill.classList.add("busy");
      } else {
        filesTabPill.hidden = true;
        filesTabPill.classList.remove("busy");
      }
    }
    if (impBadge) {
      impBadge.classList.toggle("busy", isImp);
      if (isImp) {
        const batchLbl = (impSt.totalFiles || 1) > 1 ? ` (${impSt.fileIndex || 1}/${impSt.totalFiles})` : "";
        impBadge.textContent = `Importing${batchLbl} • ${impPct}%`;
        impBadge.classList.remove("active");
      } else if (impSt.lastErrors && impSt.lastErrors.length && !(impSt.lastSummaries && impSt.lastSummaries.length)) {
        impBadge.textContent = "Import Warning";
        impBadge.classList.remove("active");
      } else if (impSt.lastSummaries && impSt.lastSummaries.length) {
        impBadge.textContent = "Import Complete";
        impBadge.classList.add("active");
      } else {
        impBadge.textContent = "Ready";
        impBadge.classList.remove("active");
      }
    }
    if (impProgWrap) {
      impProgWrap.hidden = !isImp;
      if (isImp) {
        if (impProgMsg) impProgMsg.textContent = impSt.message || `Importing ${impSt.filename || "file"}...`;
        if (impProgPct) impProgPct.textContent = `${impPct}%`;
        if (impProgFill) impProgFill.style.width = `${Math.max(4, impPct)}%`;
      }
    }
    if (chooseFilesBtn) {
      chooseFilesBtn.disabled = isImp;
      chooseFilesBtn.textContent = isImp ? "Importing in Background…" : "Choose Files";
    }
    if (isImp) {
      setImportFeedback("", "ok");
    }

    // SnapTrade Direct Sync panel state
    const stStandNote = document.getElementById("st-standalone-note");
    const stGrid = document.getElementById("st-server-grid");
    const stTabPill = document.getElementById("st-tab-pill");
    const stBadge = document.getElementById("st-conn-badge");
    const stModeSel = document.getElementById("st-auth-mode");
    const stCidIn = document.getElementById("st-client-id");
    const stUidIn = document.getElementById("st-user-id");
    const stBrkIn = document.getElementById("st-broker-slug");
    const stOnlyFid = document.getElementById("st-only-fidelity");
    const stAutoOpenSel = document.getElementById("st-auto-open-interval");
    const stAutoClosedSel = document.getElementById("st-auto-closed-interval");
    const stExtAutoSel = document.getElementById("st-ext-autosync-interval");
    const stMktDot = document.getElementById("st-mkt-dot");
    const stMktText = document.getElementById("st-mkt-text");
    const stConnBtn = document.getElementById("st-connect-btn");
    const stConnAnyBtn = document.getElementById("st-connect-any-btn");
    const stSyncBtn = document.getElementById("st-sync-now-btn");
    const stDiscBtn = document.getElementById("st-disconnect-btn");
    const stMetaUser = document.getElementById("st-meta-user");
    const stMetaAccts = document.getElementById("st-meta-accts");
    const stMetaInsts = document.getElementById("st-meta-insts");
    const stMetaLast = document.getElementById("st-meta-last");

    if (APP.serverMode) {
      if (stStandNote) stStandNote.hidden = true;
      if (stGrid) stGrid.hidden = false;
      const st = APP.snaptrade || {};
      const reg = Boolean(st.registered);
      if (stModeSel && st.authMode) stModeSel.value = st.authMode;
      if (stCidIn && !stCidIn.value && st.clientId) stCidIn.value = st.clientId;
      if (stUidIn && !stUidIn.value && st.userId && st.authMode === "commercial") stUidIn.value = st.userId;
      if (stBrkIn && st.brokerSlug !== undefined) stBrkIn.value = st.brokerSlug;
      if (stOnlyFid) stOnlyFid.checked = Boolean(st.onlyFidelity);
      const openMins = st.autoSyncMarketOpenMinutes !== undefined ? Number(st.autoSyncMarketOpenMinutes || 0) : Number(st.autoSyncMinutes || 0);
      const closedMins = st.autoSyncMarketClosedMinutes !== undefined ? Number(st.autoSyncMarketClosedMinutes || 0) : Number(st.autoSyncMinutes || 0);
      if (stAutoOpenSel) {
        stAutoOpenSel.value = String(openMins);
        stAutoOpenSel.disabled = !reg;
      }
      if (stAutoClosedSel) {
        stAutoClosedSel.value = String(closedMins);
        stAutoClosedSel.disabled = !reg;
      }
      if (stExtAutoSel) {
        const eq = APP.extQuotes || {};
        const eqMins = (typeof eq.autoSyncMinutes === "number")
          ? eq.autoSyncMinutes
          : (typeof APP.extQuoteAutoSyncMinutes === "number" ? APP.extQuoteAutoSyncMinutes : 5);
        stExtAutoSel.value = String(eqMins);
        stExtAutoSel.disabled = false;
        stExtAutoSel.title = eqMins > 0
          ? nwTr(eq.nextSyncAt
              ? `Extended-hours auto-sync every ${eqMins >= 60 && eqMins % 60 === 0 ? `${eqMins / 60}h` : `${eqMins}m`} • Next: ${fmtLocalDateTime(eq.nextSyncAt)}`
              : `Extended-hours auto-sync every ${eqMins >= 60 && eqMins % 60 === 0 ? `${eqMins / 60}h` : `${eqMins}m`}`)
          : nwTr("Extended-hours auto-sync is off (manual refresh only)");
      }
      if (stMktDot && stMktText) {
        const mktOpen = Boolean(st.usMarketOpen);
        stMktDot.classList.toggle("open", mktOpen);
        const activeM = mktOpen ? openMins : closedMins;
        const fmtM = (m) => (!m ? "manual" : (m >= 60 && m % 60 === 0 ? `every ${m / 60}h` : `every ${m}m`));
        stMktText.textContent = mktOpen
          ? `US Market Open (9:30 AM–4:00 PM ET) • Active: ${fmtM(activeM)}`
          : `US Market Closed • Active: ${fmtM(activeM)}${!activeM && openMins > 0 ? " (resumes at market open)" : ""}`;
      }
      if (stConnBtn) stConnBtn.disabled = !reg;
      if (stConnAnyBtn) stConnAnyBtn.disabled = !reg;
      document.querySelectorAll(".st-quick-broker").forEach((b) => { b.disabled = !reg; });
      const isSyncing = Boolean(st.syncing);
      if (stSyncBtn) {
        stSyncBtn.disabled = !reg || isSyncing;
        stSyncBtn.textContent = isSyncing ? "Syncing in Background…" : "Sync Accounts Now";
      }
      if (stDiscBtn) stDiscBtn.hidden = !st.configured || isSyncing;

      if (stTabPill) {
        stTabPill.textContent = isSyncing ? "Syncing…" : (reg ? (st.connectedAccountsCount > 0 ? "Connected" : "Ready") : "Setup");
        stTabPill.classList.toggle("active", reg);
      }
      if (stBadge) {
        stBadge.textContent = isSyncing
          ? "Background Sync Running"
          : (reg ? (st.connectedAccountsCount > 0 ? `${st.connectedAccountsCount} Account(s) Synced` : "Verified • Ready to Link") : "Not Configured");
        stBadge.classList.toggle("active", reg);
      }
      if (stMetaUser) stMetaUser.textContent = st.userId || "--";
      if (stMetaAccts) stMetaAccts.textContent = String(st.connectedAccountsCount || 0);
      if (stMetaInsts) {
        let instList = Array.isArray(st.connectedInstitutions) && st.connectedInstitutions.length
          ? st.connectedInstitutions
          : Array.from(new Set(Object.values(APP.vault.accounts || {}).filter((a) => a.snapTradeId).map((a) => normalizeInstitutionName(a.institution, "")).filter(Boolean))).sort();
        const freshMap = (st.institutionFreshness && typeof st.institutionFreshness === "object") ? st.institutionFreshness : {};
        const delayedSet = new Set(Array.isArray(st.delayedInstitutions) ? st.delayedInstitutions : []);
        for (const a of Object.values(APP.vault.accounts || {})) {
          if (!a || !a.snapTradeId) continue;
          const nm = normalizeInstitutionName(a.institution, "");
          if (a.institutionFreshness === "delayed" || (nm === "Fidelity" && a.institutionFreshness !== "realtime")) {
            if (nm) delayedSet.add(nm);
          }
        }
        const annotated = instList.map((nm) => {
          const isDel = delayedSet.has(nm) || freshMap[nm] === "delayed";
          return isDel ? `${nm} (EOD)` : nm;
        });
        const instStr = annotated.length ? annotated.join(", ") : "--";
        stMetaInsts.textContent = instStr;
        stMetaInsts.title = instStr;

        const stFreshBox = document.getElementById("st-freshness-callout");
        const stFreshTxt = document.getElementById("st-freshness-text");
        if (stFreshBox && stFreshTxt) {
          const delArr = Array.from(delayedSet).sort();
          if (delArr.length) {
            stFreshBox.hidden = false;
            stFreshTxt.textContent = nwTr(`${delArr.join(", ")} reports End-of-Day data only (Akoya) — intraday trades appear after overnight settlement, or instantly via Positions CSV.`);
          } else {
            stFreshBox.hidden = true;
          }
        }
      }
      if (stMetaLast) {
        const lastTxt = st.lastSyncAt ? fmtLocalDateTime(st.lastSyncAt) : "Never";
        const nextTxt = st.nextAutoSyncAt ? ` • Next: ${fmtLocalDateTime(st.nextAutoSyncAt)}` : "";
        stMetaLast.textContent = `${lastTxt}${nextTxt}`;
        stMetaLast.title = st.lastSyncAt
          ? `Last sync: ${fmtLocalDateTime(st.lastSyncAt, { includeSeconds: true })}${st.nextAutoSyncAt ? ` | Next auto-sync: ${fmtLocalDateTime(st.nextAutoSyncAt, { includeSeconds: true })}` : ""}`
          : "Never synced";
      }
      if (isSyncing && st.syncProgress && st.syncProgress.message) {
        setSnapTradeFeedback(`${st.syncProgress.message} (Running in background — you can close this dialog anytime.)`, "ok");
      } else if (st.lastSyncError) {
        const hasAuto = (openMins > 0 || closedMins > 0);
        const retryNote = (hasAuto && st.nextAutoSyncAt)
          ? ` Auto-retry scheduled for ${fmtLocalDateTime(st.nextAutoSyncAt)}${st.consecutiveFailures > 1 ? ` (attempt #${st.consecutiveFailures + 1})` : ""}.`
          : "";
        setSnapTradeFeedback(`${st.lastSyncError}${retryNote}`, "err");
      } else if (st.lastSyncSummary && Array.isArray(st.lastSyncSummary.warnings) && st.lastSyncSummary.warnings.length) {
        const w = st.lastSyncSummary.warnings;
        setSnapTradeFeedback(`Synced with ${w.length} partial account warning(s) (other accounts updated): ${w[0]}`, "ok");
      }
    } else {
      if (stStandNote) stStandNote.hidden = false;
      if (stGrid) stGrid.hidden = true;
      if (stTabPill) { stTabPill.textContent = "Server Only"; stTabPill.classList.remove("active"); }
    }

    // Plaid Trial Direct OAuth Sync panel state
    const plStandNote = document.getElementById("pl-standalone-note");
    const plGrid = document.getElementById("pl-server-grid");
    const plTabPill = document.getElementById("pl-tab-pill");
    const plBadge = document.getElementById("pl-conn-badge");
    const plEnvSel = document.getElementById("pl-env");
    const plCidIn = document.getElementById("pl-client-id");
    const plConnBtn = document.getElementById("pl-connect-btn");
    const plPollBtn = document.getElementById("pl-poll-btn");
    const plPendBox = document.getElementById("pl-pending-box");
    const plPendTxt = document.getElementById("pl-pending-text");
    const plReopenLink = document.getElementById("pl-reopen-link");
    const plItemsEl = document.getElementById("pl-items-list");
    const plSyncBtn = document.getElementById("pl-sync-now-btn");
    const plFullBtn = document.getElementById("pl-full-sync-btn");
    const plAutoSel = document.getElementById("pl-auto-hours");
    const plDiscBtn = document.getElementById("pl-disconnect-btn");
    const plMetaEnv = document.getElementById("pl-meta-env");
    const plMetaAccts = document.getElementById("pl-meta-accts");
    const plMetaInsts = document.getElementById("pl-meta-insts");
    const plMetaLast = document.getElementById("pl-meta-last");

    if (APP.serverMode) {
      if (plStandNote) plStandNote.hidden = true;
      if (plGrid) plGrid.hidden = false;
      const pl = APP.plaid || {};
      const cfgd = Boolean(pl.configured);
      const isPlSync = Boolean(pl.syncing);
      const pend = (pl.pendingLink && pl.pendingLink.active) ? pl.pendingLink : null;
      const items = Array.isArray(pl.items) ? pl.items : [];
      const hasItems = items.length > 0;

      if (plEnvSel && pl.env) plEnvSel.value = pl.env;
      if (plCidIn && !plCidIn.value && pl.clientId) plCidIn.value = pl.clientId;
      if (plConnBtn) plConnBtn.disabled = !cfgd || isPlSync;
      if (plPollBtn) plPollBtn.hidden = !pend;
      if (plPendBox) {
        plPendBox.hidden = !pend;
        if (pend) {
          if (plPendTxt) {
            plPendTxt.textContent = pend.mode === "update"
              ? `Waiting for ${pend.institutionName || "bank"} re-authentication in the Plaid tab…`
              : "Waiting for you to finish Bank of America OAuth in the Plaid tab…";
          }
          if (plReopenLink && pend.hostedLinkUrl) plReopenLink.href = pend.hostedLinkUrl;
        }
      }
      if (plSyncBtn) {
        plSyncBtn.disabled = !cfgd || !hasItems || isPlSync;
        plSyncBtn.textContent = isPlSync ? "Syncing Plaid in Background…" : "Sync Plaid Accounts Now";
      }
      if (plFullBtn) plFullBtn.disabled = !cfgd || !hasItems || isPlSync;
      if (plAutoSel) {
        plAutoSel.value = String(pl.autoSyncHours !== undefined ? pl.autoSyncHours : 6);
        plAutoSel.disabled = !cfgd;
      }
      if (plDiscBtn) plDiscBtn.hidden = !cfgd || isPlSync;

      if (plTabPill) {
        plTabPill.classList.toggle("busy", isPlSync || Boolean(pend));
        plTabPill.classList.toggle("active", cfgd && hasItems && !isPlSync && !pend);
        if (isPlSync) plTabPill.textContent = "Syncing…";
        else if (pend) plTabPill.textContent = "Linking…";
        else if (hasItems) plTabPill.textContent = "Connected";
        else if (cfgd) plTabPill.textContent = "Ready";
        else plTabPill.textContent = "Setup";
      }
      if (plBadge) {
        plBadge.classList.toggle("busy", isPlSync || Boolean(pend));
        plBadge.classList.toggle("active", cfgd && hasItems && !isPlSync);
        if (isPlSync) plBadge.textContent = "Background Sync Running";
        else if (pend) plBadge.textContent = "Awaiting OAuth";
        else if (hasItems) plBadge.textContent = `${pl.connectedAccountsCount || 0} Account(s) Linked`;
        else if (cfgd) plBadge.textContent = "Keys Saved • Ready to Link";
        else plBadge.textContent = "Not Configured";
      }

      if (plItemsEl) {
        clearEl(plItemsEl);
        for (const it of items) {
          const acCnt = Number(it.accountCount || (it.accounts && it.accounts.length) || 0);
          const subTxt = it.needsRelink
            ? "Needs OAuth re-authentication"
            : `${acCnt} account${acCnt === 1 ? "" : "s"}${it.lastSyncAt ? ` • Synced ${fmtLocalDateTime(it.lastSyncAt)}` : ""}`;
          plItemsEl.appendChild(el("div", { class: "pl-item-row" }, [
            el("div", { class: "pl-item-info" }, [
              el("span", { class: "pl-item-name", text: it.institutionName || "Linked Bank" }),
              el("span", { class: `pl-item-meta${it.needsRelink ? " neg" : ""}`, text: subTxt }),
            ]),
            el("div", { class: "pl-item-actions" }, [
              el("button", {
                type: "button",
                class: "btn-secondary btn-sm",
                "data-pl-relink": it.itemId,
                text: it.needsRelink ? "Re-link ↗" : "Reconnect ↗",
              }),
              el("button", {
                type: "button",
                class: "btn-danger btn-sm",
                "data-pl-remove": it.itemId,
                "data-pl-name": it.institutionName || "Bank",
                text: "Unlink",
              }),
            ]),
          ]));
        }
      }

      if (plMetaEnv) plMetaEnv.textContent = pl.env === "sandbox" ? "sandbox (mock)" : "production (Trial)";
      if (plMetaAccts) plMetaAccts.textContent = String(pl.connectedAccountsCount || 0);
      if (plMetaInsts) {
        const instStr = (pl.connectedInstitutions && pl.connectedInstitutions.length) ? pl.connectedInstitutions.join(", ") : "--";
        plMetaInsts.textContent = instStr;
        plMetaInsts.title = instStr;
      }
      if (plMetaLast) {
        const lastTxt = pl.lastSyncAt ? fmtLocalDateTime(pl.lastSyncAt) : "Never";
        const nextTxt = pl.nextAutoSyncAt ? ` • Next: ${fmtLocalDateTime(pl.nextAutoSyncAt)}` : "";
        plMetaLast.textContent = `${lastTxt}${nextTxt}`;
      }
      if (isPlSync && pl.syncProgress && pl.syncProgress.message) {
        setPlaidFeedback(`${pl.syncProgress.message} (Running in background — you can close this dialog anytime.)`, "ok");
      } else if (pl.lastSyncError) {
        setPlaidFeedback(pl.lastSyncError, "err");
      } else if (pl.lastSyncSummary && Array.isArray(pl.lastSyncSummary.warnings) && pl.lastSyncSummary.warnings.length) {
        setPlaidFeedback(`Synced with warning: ${pl.lastSyncSummary.warnings[0]}`, "ok");
      }
    } else {
      if (plStandNote) plStandNote.hidden = false;
      if (plGrid) plGrid.hidden = true;
      if (plTabPill) { plTabPill.textContent = "Server Only"; plTabPill.classList.remove("active"); }
    }

    // Direct Home Wi-Fi Sync panel state
    const wfStandNote = document.getElementById("wf-standalone-note");
    const wfGrid = document.getElementById("wf-server-grid");
    const wfTabPill = document.getElementById("wf-tab-pill");
    const wfBadge = document.getElementById("wf-conn-badge");
    const wfDevName = document.getElementById("wf-device-name");
    const wfPortIn = document.getElementById("wf-port");
    const wfHostChk = document.getElementById("wf-host-enabled");
    const wfOnEditChk = document.getElementById("wf-sync-on-edit");
    const wfCfgChk = document.getElementById("wf-sync-configs");
    const wfHostCard = document.getElementById("wf-host-card");
    const wfHostLan = document.getElementById("wf-host-lan-url");
    const wfHostPill = document.getElementById("wf-host-pill");
    const wfPeerIn = document.getElementById("wf-peer-url");
    const wfSyncBtn = document.getElementById("wf-sync-now-btn");
    const wfAutoSel = document.getElementById("wf-auto-minutes");
    const wfDiscBtn = document.getElementById("wf-disconnect-btn");
    const wfMetaLocal = document.getElementById("wf-meta-local");
    const wfMetaCrypto = document.getElementById("wf-meta-crypto");
    const wfMetaPeer = document.getElementById("wf-meta-peer");
    const wfMetaLast = document.getElementById("wf-meta-last");

    if (APP.serverMode) {
      if (wfStandNote) wfStandNote.hidden = true;
      if (wfGrid) wfGrid.hidden = false;
      const wf = APP.wifiSync || {};
      const isWfSync = Boolean(wf.syncing);
      const hostList = Boolean(wf.hostListening);
      const hostEn = Boolean(wf.hostEnabled);
      const peerRdy = Boolean(wf.peerReady);
      const hasPass = Boolean(wf.hasPassphrase);
      const hasAny = Boolean(hostEn || hasPass || wf.peerUrl);

      if (wfDevName && !wfDevName.value && wf.deviceName) wfDevName.value = wf.deviceName;
      if (wfPortIn && document.activeElement !== wfPortIn && wf.port) wfPortIn.value = String(wf.port);
      if (wfHostChk) wfHostChk.checked = hostEn;
      if (wfOnEditChk && wf.syncOnEdit !== undefined) wfOnEditChk.checked = Boolean(wf.syncOnEdit);
      if (wfCfgChk && wf.syncConfigs !== undefined) wfCfgChk.checked = Boolean(wf.syncConfigs);
      if (wfPeerIn && !wfPeerIn.value && wf.peerUrl) wfPeerIn.value = wf.peerUrl;

      if (wfHostCard) wfHostCard.hidden = !(hostList && hasPass);
      if (wfHostLan) {
        const urls = Array.isArray(wf.lanUrls) ? wf.lanUrls : [];
        wfHostLan.textContent = urls.length ? urls.join(" • ") : `port ${wf.port || 8785}`;
      }
      if (wfHostPill) {
        wfHostPill.textContent = nwTr(hostList ? `Listening :${wf.port || 8785}` : "Off");
      }
      if (wfSyncBtn) {
        wfSyncBtn.disabled = !peerRdy || isWfSync;
        wfSyncBtn.textContent = nwTr(isWfSync ? "Syncing over Home Wi-Fi…" : "Sync over Home Wi-Fi Now");
      }
      if (wfAutoSel) {
        wfAutoSel.value = String(wf.autoSyncMinutes !== undefined ? wf.autoSyncMinutes : 15);
        wfAutoSel.disabled = !peerRdy;
      }
      if (wfDiscBtn) wfDiscBtn.hidden = !hasAny || isWfSync;

      if (wfTabPill) {
        wfTabPill.classList.toggle("busy", isWfSync);
        wfTabPill.classList.toggle("active", (peerRdy || (hostList && hasPass)) && !isWfSync);
        if (isWfSync) wfTabPill.textContent = nwTr("Syncing…");
        else if (hostList && peerRdy) wfTabPill.textContent = nwTr("Host + Peer");
        else if (hostList && hasPass) wfTabPill.textContent = nwTr("Host ON");
        else if (peerRdy) wfTabPill.textContent = nwTr("Paired");
        else wfTabPill.textContent = nwTr("Off");
      }
      if (wfBadge) {
        wfBadge.classList.toggle("busy", isWfSync);
        wfBadge.classList.toggle("active", (peerRdy || (hostList && hasPass)) && !isWfSync);
        if (isWfSync) wfBadge.textContent = nwTr("Wi-Fi Sync Running");
        else if (wf.hostError) wfBadge.textContent = nwTr("Port Error");
        else if (hostList && peerRdy) wfBadge.textContent = nwTr("Host + Peer Ready");
        else if (hostList && hasPass) wfBadge.textContent = nwTr("Host Listening");
        else if (peerRdy) wfBadge.textContent = nwTr("Peer Paired");
        else if (hasPass) wfBadge.textContent = nwTr("Ready to Pair");
        else wfBadge.textContent = nwTr("Off");
      }
      if (wfMetaLocal) {
        wfMetaLocal.textContent = hostList
          ? ((wf.lanIps && wf.lanIps[0]) ? `${wf.lanIps[0]}:${wf.port}` : `:${wf.port}`)
          : nwTr("Off");
      }
      if (wfMetaCrypto) {
        wfMetaCrypto.textContent = nwTr(hasPass ? "MNWENC1 E2EE" : "Passphrase Needed");
      }
      if (wfMetaPeer) {
        wfMetaPeer.textContent = wf.peerUrl ? (wf.peerName ? `${wf.peerName} (${wf.peerUrl})` : wf.peerUrl) : "--";
      }
      if (wfMetaLast) {
        const lastTxt = wf.lastSyncAt ? fmtLocalDateTime(wf.lastSyncAt) : nwTr("Never");
        const nextTxt = wf.nextAutoSyncAt ? ` • ${nwTr("Next")}: ${fmtLocalDateTime(wf.nextAutoSyncAt)}` : "";
        wfMetaLast.textContent = `${lastTxt}${nextTxt}`;
      }
      if (isWfSync && wf.syncProgress && wf.syncProgress.message) {
        setWifiSyncFeedback(wf.syncProgress.message, "ok");
      } else if (wf.hostError) {
        setWifiSyncFeedback(wf.hostError, "err");
      } else if (wf.lastError) {
        setWifiSyncFeedback(wf.lastError, "err");
      }
    } else {
      if (wfStandNote) wfStandNote.hidden = false;
      if (wfGrid) wfGrid.hidden = true;
      if (wfTabPill) { wfTabPill.textContent = nwTr("Server Only"); wfTabPill.classList.remove("active"); }
    }

    // Encrypted GitHub Private Repository Sync panel state
    const ghStandNote = document.getElementById("gh-standalone-note");
    const ghGrid = document.getElementById("gh-server-grid");
    const ghTabPill = document.getElementById("gh-tab-pill");
    const ghBadge = document.getElementById("gh-conn-badge");
    const ghRepoIn = document.getElementById("gh-repo");
    const ghBranchIn = document.getElementById("gh-branch");
    const ghPathIn = document.getElementById("gh-file-path");
    const ghOnEditChk = document.getElementById("gh-sync-on-edit");
    const ghCfgChk = document.getElementById("gh-sync-configs");
    const ghSyncBtn = document.getElementById("gh-sync-now-btn");
    const ghPullOverrideBtn = document.getElementById("gh-pull-override-btn");
    const ghAutoSel = document.getElementById("gh-auto-minutes");
    const ghDiscBtn = document.getElementById("gh-disconnect-btn");
    const ghDelRemBtn = document.getElementById("gh-delete-remote-btn");
    const ghMetaUser = document.getElementById("gh-meta-user");
    const ghMetaCrypto = document.getElementById("gh-meta-crypto");
    const ghMetaRepo = document.getElementById("gh-meta-repo");
    const ghMetaLast = document.getElementById("gh-meta-last");

    if (APP.serverMode) {
      if (ghStandNote) ghStandNote.hidden = true;
      if (ghGrid) ghGrid.hidden = false;
      const gh = APP.githubSync || {};
      const cfgd = Boolean(gh.configured);
      const ready = Boolean(gh.ready);
      const isGhSync = Boolean(gh.syncing);

      if (ghRepoIn && !ghRepoIn.value && gh.fullRepo) ghRepoIn.value = gh.fullRepo;
      if (ghBranchIn && document.activeElement !== ghBranchIn && gh.branch) ghBranchIn.value = gh.branch;
      if (ghPathIn && document.activeElement !== ghPathIn && gh.filePath) ghPathIn.value = gh.filePath;
      if (ghOnEditChk && gh.syncOnEdit !== undefined) ghOnEditChk.checked = Boolean(gh.syncOnEdit);
      if (ghCfgChk && gh.syncConfigs !== undefined) ghCfgChk.checked = Boolean(gh.syncConfigs);
      const promoteOverride = Boolean(ready && gh.remoteExists && gh.localIsEmptyOrDemo && !gh.lastSyncAt);
      if (ghSyncBtn) {
        ghSyncBtn.disabled = !ready || isGhSync;
        ghSyncBtn.classList.toggle("btn-primary", !promoteOverride);
        ghSyncBtn.classList.toggle("btn-secondary", promoteOverride);
        ghSyncBtn.textContent = nwTr(isGhSync ? "Syncing with GitHub…" : "Sync with GitHub Now");
      }
      if (ghPullOverrideBtn) {
        ghPullOverrideBtn.disabled = !ready || isGhSync;
        ghPullOverrideBtn.classList.toggle("btn-primary", promoteOverride);
        ghPullOverrideBtn.classList.toggle("btn-secondary", !promoteOverride);
        ghPullOverrideBtn.textContent = nwTr(isGhSync ? "Syncing with GitHub…" : "Use GitHub Data (Override Local)");
      }
      if (ghAutoSel) {
        ghAutoSel.value = String(gh.autoSyncMinutes !== undefined ? gh.autoSyncMinutes : 15);
        ghAutoSel.disabled = !ready;
      }
      if (ghDiscBtn) ghDiscBtn.hidden = !(cfgd || gh.hasPassphrase) || isGhSync;
      if (ghDelRemBtn) ghDelRemBtn.hidden = !(ready && (gh.remoteSha || gh.remoteExists)) || isGhSync;

      if (ghTabPill) {
        ghTabPill.classList.toggle("busy", isGhSync);
        ghTabPill.classList.toggle("active", ready && !isGhSync);
        if (isGhSync) ghTabPill.textContent = nwTr("Syncing…");
        else if (ready) ghTabPill.textContent = nwTr("Encrypted");
        else if (cfgd) ghTabPill.textContent = nwTr("Passphrase");
        else ghTabPill.textContent = nwTr("Setup");
      }
      if (ghBadge) {
        ghBadge.classList.toggle("busy", isGhSync);
        ghBadge.classList.toggle("active", ready && !isGhSync);
        if (isGhSync) ghBadge.textContent = nwTr("GitHub Sync Running");
        else if (ready) ghBadge.textContent = nwTr("Private Repo E2EE");
        else if (cfgd) ghBadge.textContent = nwTr("Passphrase Required");
        else ghBadge.textContent = nwTr("Not Configured");
      }
      if (ghMetaUser) ghMetaUser.textContent = gh.userLogin ? `@${gh.userLogin}` : "--";
      if (ghMetaCrypto) ghMetaCrypto.textContent = nwTr(gh.hasPassphrase ? "MNWENC1 E2EE" : "Passphrase Needed");
      if (ghMetaRepo) {
        if (gh.fullRepo) {
          const kb = gh.remoteSize ? ` • ${(Number(gh.remoteSize) / 1024).toFixed(1)} KB` : "";
          ghMetaRepo.textContent = `${gh.fullRepo}:${gh.branch || "main"}/${gh.filePath || "mynetworth_vault.enc"}${kb}`;
          ghMetaRepo.title = ghMetaRepo.textContent;
        } else {
          ghMetaRepo.textContent = "--";
        }
      }
      if (ghMetaLast) {
        const lastTxt = gh.lastSyncAt ? fmtLocalDateTime(gh.lastSyncAt) : nwTr("Never");
        const nextTxt = gh.nextAutoSyncAt ? ` • ${nwTr("Next")}: ${fmtLocalDateTime(gh.nextAutoSyncAt)}` : "";
        ghMetaLast.textContent = `${lastTxt}${nextTxt}`;
      }
      if (isGhSync && gh.syncProgress && gh.syncProgress.message) {
        setGitHubSyncFeedback(gh.syncProgress.message, "ok");
      } else if (gh.lastError) {
        setGitHubSyncFeedback(gh.lastError, "err");
      }
    } else {
      if (ghStandNote) ghStandNote.hidden = false;
      if (ghGrid) ghGrid.hidden = true;
      if (ghTabPill) { ghTabPill.textContent = nwTr("Server Only"); ghTabPill.classList.remove("active"); }
    }

    // Encrypted Google Drive Cloud Sync panel state
    const gdStandNote = document.getElementById("gd-standalone-note");
    const gdGrid = document.getElementById("gd-server-grid");
    const gdTabPill = document.getElementById("gd-tab-pill");
    const gdBadge = document.getElementById("gd-conn-badge");
    const gdCidIn = document.getElementById("gd-client-id");
    const gdSyncOnEdit = document.getElementById("gd-sync-on-edit");
    const gdSyncConfigs = document.getElementById("gd-sync-configs");
    const gdSignInBtn = document.getElementById("gd-signin-btn");
    const gdSyncBtn = document.getElementById("gd-sync-now-btn");
    const gdAutoSel = document.getElementById("gd-auto-minutes");
    const gdDiscBtn = document.getElementById("gd-disconnect-btn");
    const gdDelRemBtn = document.getElementById("gd-delete-remote-btn");
    const gdMetaEmail = document.getElementById("gd-meta-email");
    const gdMetaCrypto = document.getElementById("gd-meta-crypto");
    const gdMetaFile = document.getElementById("gd-meta-file");
    const gdMetaLast = document.getElementById("gd-meta-last");

    if (APP.serverMode) {
      if (gdStandNote) gdStandNote.hidden = true;
      if (gdGrid) gdGrid.hidden = false;
      const gd = APP.gdrive || {};
      const cfgd = Boolean(gd.configured);
      const conn = Boolean(gd.connected);
      const ready = Boolean(gd.ready);
      const isGdSync = Boolean(gd.syncing);
      const isOAuthPend = Boolean(gd.oauthPending);

      if (gdCidIn && !gdCidIn.value && gd.clientId) gdCidIn.value = gd.clientId;
      if (gdSyncOnEdit && gd.syncOnEdit !== undefined) gdSyncOnEdit.checked = Boolean(gd.syncOnEdit);
      if (gdSyncConfigs && gd.syncConfigs !== undefined) gdSyncConfigs.checked = Boolean(gd.syncConfigs);
      if (gdSignInBtn) {
        gdSignInBtn.disabled = !cfgd || isGdSync;
        gdSignInBtn.textContent = nwTr(conn ? "Reconnect Google Account ↗" : "Sign in with Google ↗");
      }
      if (gdSyncBtn) {
        gdSyncBtn.disabled = !ready || isGdSync;
        gdSyncBtn.textContent = nwTr(isGdSync ? "Syncing with Google Drive…" : "Sync with Google Drive Now");
      }
      if (gdAutoSel) {
        gdAutoSel.value = String(gd.autoSyncMinutes !== undefined ? gd.autoSyncMinutes : 15);
        gdAutoSel.disabled = !ready;
      }
      if (gdDiscBtn) gdDiscBtn.hidden = !(cfgd || conn || gd.hasPassphrase) || isGdSync;
      if (gdDelRemBtn) gdDelRemBtn.hidden = !(conn && gd.fileId) || isGdSync;

      if (gdTabPill) {
        gdTabPill.classList.toggle("busy", isGdSync || isOAuthPend);
        gdTabPill.classList.toggle("active", ready && !isGdSync && !isOAuthPend);
        if (isGdSync) gdTabPill.textContent = nwTr("Syncing…");
        else if (isOAuthPend) gdTabPill.textContent = nwTr("Signing In…");
        else if (ready) gdTabPill.textContent = nwTr("Encrypted");
        else if (conn) gdTabPill.textContent = nwTr("Passphrase");
        else if (cfgd) gdTabPill.textContent = nwTr("Sign In");
        else gdTabPill.textContent = nwTr("Setup");
      }
      if (gdBadge) {
        gdBadge.classList.toggle("busy", isGdSync || isOAuthPend);
        gdBadge.classList.toggle("active", ready && !isGdSync);
        if (isGdSync) gdBadge.textContent = nwTr("Cloud Sync Running");
        else if (isOAuthPend) gdBadge.textContent = nwTr("Awaiting Google Sign-In");
        else if (ready) gdBadge.textContent = nwTr("E2EE Connected");
        else if (conn) gdBadge.textContent = nwTr("Passphrase Required");
        else if (cfgd) gdBadge.textContent = nwTr("Ready to Sign In");
        else gdBadge.textContent = nwTr("Not Configured");
      }
      if (gdMetaEmail) {
        gdMetaEmail.textContent = gd.userEmail || (conn ? nwTr("Connected") : "--");
        gdMetaEmail.title = gd.userEmail || "";
      }
      if (gdMetaCrypto) {
        gdMetaCrypto.textContent = nwTr(gd.hasPassphrase ? "PBKDF2 + E2EE" : "Passphrase Needed");
      }
      if (gdMetaFile) {
        if (gd.fileId) {
          const kb = gd.remoteSize ? ` • ${(Number(gd.remoteSize) / 1024).toFixed(1)} KB` : "";
          gdMetaFile.textContent = `mynetworth_vault.enc${kb}`;
        } else {
          gdMetaFile.textContent = nwTr(ready ? "Will create on first sync" : "--");
        }
      }
      if (gdMetaLast) {
        const lastTxt = gd.lastSyncAt ? fmtLocalDateTime(gd.lastSyncAt) : nwTr("Never");
        const nextTxt = gd.nextAutoSyncAt ? ` • ${nwTr("Next")}: ${fmtLocalDateTime(gd.nextAutoSyncAt)}` : "";
        gdMetaLast.textContent = `${lastTxt}${nextTxt}`;
      }
      if (isGdSync && gd.syncProgress && gd.syncProgress.message) {
        setGDriveFeedback(gd.syncProgress.message, "ok");
      } else if (gd.lastError) {
        setGDriveFeedback(gd.lastError, "err");
      }
    } else {
      if (gdStandNote) gdStandNote.hidden = false;
      if (gdGrid) gdGrid.hidden = true;
      if (gdTabPill) { gdTabPill.textContent = nwTr("Server Only"); gdTabPill.classList.remove("active"); }
    }

    if (APP.serverMode && APP.watcher) {
      if (srvPanel) srvPanel.hidden = false;
      if (standNote) standNote.hidden = true;
      if (pill) {
        pill.textContent = APP.watcher.running ? "Watcher Running" : "Server Ready";
        pill.classList.toggle("active", Boolean(APP.watcher.running));
      }
      if (pathEl) pathEl.textContent = APP.watcher.importsDir || "./imports";
      if (chkDl) chkDl.checked = Boolean(APP.watcher.watchDownloads);

      if (feedEl) {
        clearEl(feedEl);
        const evs = APP.watcher.events || [];
        if (!evs.length) {
          feedEl.appendChild(el("div", { class: "muted", text: "Waiting for CSV or PDF files in watched folders..." }));
        } else {
          for (const ev of evs.slice(0, 8)) {
            feedEl.appendChild(el("div", { class: "imp-log-row" }, [
              el("span", { text: ev.filename }),
              el("span", {
                class: `mono ${ev.status === "ok" ? "pos" : "neg"}`,
                text: ev.status === "ok" ? `+${ev.added} (${ev.kind})` : "Parse error",
                title: ev.error || "",
              }),
            ]));
          }
        }
      }
    } else {
      if (srvPanel) srvPanel.hidden = true;
      if (standNote) standNote.hidden = false;
      if (pill) {
        pill.textContent = "Standalone file://";
        pill.classList.remove("active");
      }
    }

    if (histEl) {
      clearEl(histEl);
      const imps = APP.vault.imports || [];
      if (!imps.length) {
        histEl.appendChild(el("div", { class: "muted", text: "No files imported yet." }));
      } else {
        for (const imp of imps.slice(0, 12)) {
          const dupNote = imp.rowsSkippedDup ? ` • ${imp.rowsSkippedDup} dup` : "";
          const when = imp.importedAt ? ` • ${fmtLocalDateTime(imp.importedAt)}` : "";
          histEl.appendChild(el("div", { class: "imp-log-row" }, [
            el("span", { style: { overflow: "hidden", textOverflow: "ellipsis", whiteSpace: "nowrap" }, text: imp.filename, title: `${imp.filename}${when}` }),
            el("span", { class: "mono pos", text: `+${imp.rowsAdded}${dupNote}` }),
          ]));
        }
      }
    }

    const expFullBtn = document.getElementById("btn-export-full-backup");
    if (expFullBtn) expFullBtn.hidden = !APP.serverMode;

    // Populate single-account clear picker inside Vault Tools
    const clearAcctSel = document.getElementById("clear-acct-select");
    const clearOneBtn = document.getElementById("btn-clear-one-acct");
    if (clearAcctSel) {
      const prevVal = clearAcctSel.value;
      const accts = Object.values((APP.vault && APP.vault.accounts) || {})
        .filter((a) => a && a.id && !String(a.id).startsWith("FA_"))
        .sort((a, b) => {
          const ia = normalizeInstitutionName(a.institution, "Other");
          const ib = normalizeInstitutionName(b.institution, "Other");
          return ia.localeCompare(ib) || String(a.name || "").localeCompare(String(b.name || ""));
        });
      clearEl(clearAcctSel);
      clearAcctSel.appendChild(el("option", { value: "", text: accts.length ? "Clear single account (keeps others)…" : "No accounts loaded" }));
      for (const a of accts) {
        const inst = normalizeInstitutionName(a.institution, "");
        const tag = a.clearedAt ? " [Cleared]" : ` — ${fmtMoney(a.currentValue || 0, { compact: true })}`;
        const dispNum = fmtAccountNumber(a.maskedNumber);
        const label = `${inst ? `${inst} • ` : ""}${fmtAccountName(a)}${dispNum ? ` (${dispNum})` : ""}${tag}`;
        clearAcctSel.appendChild(el("option", { value: a.id, text: label }));
      }
      clearAcctSel.value = accts.some((a) => a.id === prevVal) ? prevVal : "";
      clearAcctSel.disabled = accts.length === 0;
      if (clearOneBtn) clearOneBtn.disabled = !clearAcctSel.value;
    }
  }
