  // --- Fixed Assets (Houses, Cars & Property) View Controller ---
  let faBound = false;
  let faActiveKind = "house"; // house | car | other
  let faEditingId = null;
  let faLastEstimate = null;
  let faModelTimer = null;

  function _setFaFeedback(msg, kind = "info") {
    const box = document.getElementById("fa-est-preview");
    if (!box) return;
    if (!msg) {
      box.hidden = true;
      clearEl(box);
      return;
    }
    box.hidden = false;
    box.className = `fa-est-preview ${kind}`;
    clearEl(box);
    box.appendChild(el("div", { class: "fa-est-msg", text: msg }));
  }

  function _renderEstimatePreview(est) {
    const box = document.getElementById("fa-est-preview");
    if (!box || !est) return;
    box.hidden = false;
    box.className = "fa-est-preview ok";
    clearEl(box);
    const meta = est.valuationMeta || {};
    const rng = Array.isArray(est.valueRange) && est.valueRange.length === 2
      ? `Range ${fmtMoney(est.valueRange[0], { compact: true })} – ${fmtMoney(est.valueRange[1], { compact: true })}`
      : "";
    const extra = est.kind === "house"
      ? (meta.zhviYoYPct !== null && meta.zhviYoYPct !== undefined ? ` • 1Y ZIP ${meta.zhviYoYPct >= 0 ? "+" : ""}${meta.zhviYoYPct}%` : "")
      : (meta.retainedPct ? ` • ${meta.retainedPct}% of ${fmtMoney(meta.origMsrp, { compact: true })} MSRP` : "");

    box.appendChild(el("div", { class: "fa-est-top" }, [
      el("span", { class: "fa-est-val", text: fmtMoney(est.estimatedValue, { decimals: 0 }) }),
      el("span", { class: "fa-est-rng", text: `${rng}${extra}` }),
    ]));
    box.appendChild(el("div", { class: "fa-est-src", text: est.valuationSource || "" }));

    const links = [];
    if (meta.redfinUrl) links.push(el("a", { href: meta.redfinUrl, target: "_blank", rel: "noopener noreferrer", class: "fa-ext-link", text: "Check Redfin ↗" }));
    if (meta.zillowUrl) links.push(el("a", { href: meta.zillowUrl, target: "_blank", rel: "noopener noreferrer", class: "fa-ext-link", text: "Check Zillow ↗" }));
    if (meta.kbbUrl) links.push(el("a", { href: meta.kbbUrl, target: "_blank", rel: "noopener noreferrer", class: "fa-ext-link", text: "Check KBB ↗" }));
    if (meta.edmundsUrl) links.push(el("a", { href: meta.edmundsUrl, target: "_blank", rel: "noopener noreferrer", class: "fa-ext-link", text: "Check Edmunds ↗" }));
    if (links.length) {
      box.appendChild(el("div", { class: "fa-est-links" }, links));
    }
  }

  function _setFaFormKind(kind) {
    faActiveKind = ["house", "car", "other"].includes(kind) ? kind : "house";
    document.querySelectorAll("#fa-kind-seg .seg-btn").forEach((b) => {
      b.classList.toggle("active", b.dataset.kind === faActiveKind);
    });
    const houseSec = document.getElementById("fa-sec-house");
    const carSec = document.getElementById("fa-sec-car");
    const otherSec = document.getElementById("fa-sec-other");
    const estBtn = document.getElementById("fa-estimate-btn");
    if (houseSec) houseSec.hidden = faActiveKind !== "house";
    if (carSec) carSec.hidden = faActiveKind !== "car";
    if (otherSec) otherSec.hidden = faActiveKind !== "other";
    if (estBtn) {
      estBtn.hidden = faActiveKind === "other";
      estBtn.textContent = faActiveKind === "house" ? "Estimate Home Value Online" : "Estimate Car Value Online";
    }
    const loanLbl = document.getElementById("fa-loan-lbl");
    if (loanLbl) {
      loanLbl.textContent = faActiveKind === "house"
        ? "Linked Mortgage ($)"
        : (faActiveKind === "car" ? "Linked Auto Loan ($)" : "Linked Loan ($)");
    }
  }

  function _resetFaForm() {
    faEditingId = null;
    faLastEstimate = null;
    const clearVal = (id, def = "") => { const n = document.getElementById(id); if (n) n.value = def; };
    clearVal("fa-name", "");
    clearVal("fa-value", "");
    clearVal("fa-loan", "0");
    clearVal("fa-purchase-price", "");
    clearVal("fa-purchase-date", "");
    clearVal("fa-address", "");
    clearVal("fa-prop-type", "sfr");
    clearVal("fa-beds", "3");
    clearVal("fa-sqft", "");
    clearVal("fa-vin", "");
    clearVal("fa-car-year", String(new Date().getFullYear() - 3));
    clearVal("fa-car-make", "");
    clearVal("fa-car-model", "");
    clearVal("fa-car-trim", "standard");
    clearVal("fa-car-mileage", "");
    clearVal("fa-car-cond", "good");
    clearVal("fa-other-cat", "Property");
    const chk = document.getElementById("fa-include-nw");
    if (chk) chk.checked = true;
    const saveBtn = document.getElementById("fa-save-btn");
    if (saveBtn) saveBtn.textContent = "Save Fixed Asset";
    const cancelBtn = document.getElementById("fa-cancel-edit-btn");
    if (cancelBtn) cancelBtn.hidden = true;
    _setFaFeedback("");
  }

  function _loadAssetIntoForm(asset) {
    if (!asset) return;
    _resetFaForm();
    faEditingId = asset.id;
    _setFaFormKind(asset.kind || "other");
    const setV = (id, val) => { const n = document.getElementById(id); if (n) n.value = val !== undefined && val !== null ? String(val) : ""; };
    const meta = asset.valuationMeta || {};

    setV("fa-name", asset.name || "");
    setV("fa-value", asset.estimatedValue ? Math.round(asset.estimatedValue) : "");
    setV("fa-loan", asset.loanBalance ? Math.round(asset.loanBalance) : "0");
    setV("fa-purchase-price", asset.purchasePrice ? Math.round(asset.purchasePrice) : "");
    setV("fa-purchase-date", asset.purchaseDate || "");
    const chk = document.getElementById("fa-include-nw");
    if (chk) chk.checked = asset.includeInNetWorth !== false;

    if (asset.kind === "house") {
      setV("fa-address", meta.address || "");
      setV("fa-prop-type", meta.propertyType || "sfr");
      setV("fa-beds", meta.bedrooms !== undefined ? meta.bedrooms : "3");
      setV("fa-sqft", meta.sqft || "");
    } else if (asset.kind === "car") {
      setV("fa-vin", meta.vin || "");
      setV("fa-car-year", meta.year || new Date().getFullYear() - 3);
      setV("fa-car-make", meta.make || "");
      setV("fa-car-model", meta.model || "");
      setV("fa-car-trim", meta.trimTier || "standard");
      setV("fa-car-mileage", meta.mileage !== undefined ? meta.mileage : "");
      setV("fa-car-cond", meta.condition || "good");
    } else {
      setV("fa-other-cat", meta.category || "Property");
    }

    faLastEstimate = {
      kind: asset.kind,
      estimatedValue: asset.estimatedValue,
      asOf: asset.asOf,
      valuationSource: asset.valuationSource,
      valuationMeta: meta,
      history: asset.history,
    };

    const saveBtn = document.getElementById("fa-save-btn");
    if (saveBtn) saveBtn.textContent = "Update Asset";
    const cancelBtn = document.getElementById("fa-cancel-edit-btn");
    if (cancelBtn) cancelBtn.hidden = false;
  }

  async function _populateCarModelsDatalist() {
    const mk = (document.getElementById("fa-car-make")?.value || "").trim();
    const yr = Number(document.getElementById("fa-car-year")?.value || 0);
    const dl = document.getElementById("fa-car-model-list");
    if (!dl || !mk || yr < 1985) return;
    let models = [];
    if (APP.serverMode) {
      models = await fetchVehicleModelsApi(mk, yr);
    }
    if (!models.length) {
      const mkLow = mk.toLowerCase();
      models = Object.keys(CLIENT_CAR_MODELS)
        .filter((k) => k.startsWith(`${mkLow}|`))
        .map((k) => k.split("|")[1].replace(/\b\w/g, (c) => c.toUpperCase()));
    }
    clearEl(dl);
    for (const m of models.slice(0, 80)) {
      dl.appendChild(el("option", { value: m }));
    }
  }

  async function _runOnlineEstimate() {
    const btn = document.getElementById("fa-estimate-btn");
    const origTxt = btn ? btn.textContent : "";
    if (btn) { btn.disabled = true; btn.textContent = "Estimating online…"; }
    _setFaFeedback(
      faActiveKind === "house"
        ? "Querying US Census Geocoder & Zillow Research ZHVI…"
        : "Querying US DOT NHTSA vPIC & US Auto Market Curve…",
      "info"
    );

    try {
      const payload = faActiveKind === "house"
        ? {
            kind: "house",
            address: (document.getElementById("fa-address")?.value || "").trim(),
            propertyType: document.getElementById("fa-prop-type")?.value || "sfr",
            bedrooms: Number(document.getElementById("fa-beds")?.value || 0),
            sqft: Number(document.getElementById("fa-sqft")?.value || 0),
            purchasePrice: Number(document.getElementById("fa-purchase-price")?.value || 0),
            purchaseDate: (document.getElementById("fa-purchase-date")?.value || "").trim(),
          }
        : {
            kind: "car",
            year: Number(document.getElementById("fa-car-year")?.value || 0),
            make: (document.getElementById("fa-car-make")?.value || "").trim(),
            model: (document.getElementById("fa-car-model")?.value || "").trim(),
            trimTier: document.getElementById("fa-car-trim")?.value || "standard",
            mileage: (document.getElementById("fa-car-mileage")?.value || "").trim(),
            condition: document.getElementById("fa-car-cond")?.value || "good",
            vin: (document.getElementById("fa-vin")?.value || "").trim(),
            purchasePrice: Number(document.getElementById("fa-purchase-price")?.value || 0),
            purchaseDate: (document.getElementById("fa-purchase-date")?.value || "").trim(),
          };

      const est = APP.serverMode
        ? await estimateFixedAssetApi(payload)
        : (faActiveKind === "house" ? estimateHouseClientFallback(payload) : estimateCarClient(payload));

      faLastEstimate = est;
      const valEl = document.getElementById("fa-value");
      if (valEl) valEl.value = String(Math.round(est.estimatedValue));
      const nameEl = document.getElementById("fa-name");
      if (nameEl && !nameEl.value.trim() && est.suggestedName) {
        nameEl.value = est.suggestedName;
      }
      _renderEstimatePreview(est);
    } catch (err) {
      _setFaFeedback(err.message || String(err), "err");
    } finally {
      if (btn) { btn.disabled = false; btn.textContent = origTxt; }
    }
  }

  async function _saveFixedAssetForm(e) {
    if (e) e.preventDefault();
    const valNum = Number(document.getElementById("fa-value")?.value || 0);
    if (!(valNum > 0)) {
      if (faActiveKind !== "other") {
        // Automatically run online estimate if user clicked Save before Estimate!
        await _runOnlineEstimate();
      }
      if (!(Number(document.getElementById("fa-value")?.value || 0) > 0)) {
        _setFaFeedback("Enter a positive Estimated Market Value or click Estimate Online first.", "err");
        return;
      }
    }

    const finalVal = Math.max(0, Number(document.getElementById("fa-value")?.value || 0));
    const loanVal = Math.max(0, Number(document.getElementById("fa-loan")?.value || 0));
    const pPrice = Math.max(0, Number(document.getElementById("fa-purchase-price")?.value || 0));
    const pDate = (document.getElementById("fa-purchase-date")?.value || "").trim();
    const includeNw = Boolean(document.getElementById("fa-include-nw")?.checked);

    let meta = {};
    let defaultName = "Fixed Asset";
    if (faActiveKind === "house") {
      const addr = (document.getElementById("fa-address")?.value || "").trim();
      defaultName = addr.split(",")[0].trim() || "Primary Residence";
      meta = Object.assign({}, (faLastEstimate && faLastEstimate.kind === "house" ? faLastEstimate.valuationMeta : {}), {
        address: addr,
        propertyType: document.getElementById("fa-prop-type")?.value || "sfr",
        bedrooms: Number(document.getElementById("fa-beds")?.value || 0),
        sqft: Number(document.getElementById("fa-sqft")?.value || 0),
      });
    } else if (faActiveKind === "car") {
      const yr = Number(document.getElementById("fa-car-year")?.value || 0);
      const mk = (document.getElementById("fa-car-make")?.value || "").trim();
      const md = (document.getElementById("fa-car-model")?.value || "").trim();
      defaultName = `${yr} ${mk} ${md}`.trim() || "Vehicle";
      meta = Object.assign({}, (faLastEstimate && faLastEstimate.kind === "car" ? faLastEstimate.valuationMeta : {}), {
        year: yr,
        make: mk,
        model: md,
        trimTier: document.getElementById("fa-car-trim")?.value || "standard",
        mileage: Number(document.getElementById("fa-car-mileage")?.value || 0),
        condition: document.getElementById("fa-car-cond")?.value || "good",
        vin: (document.getElementById("fa-vin")?.value || "").trim().toUpperCase(),
      });
    } else {
      meta = { category: (document.getElementById("fa-other-cat")?.value || "Property").trim() };
    }

    const matchedEst = faLastEstimate && faLastEstimate.kind === faActiveKind && Math.abs(Number(faLastEstimate.estimatedValue || 0) - finalVal) < 2;
    const rawAsset = {
      id: faEditingId || undefined,
      kind: faActiveKind,
      name: (document.getElementById("fa-name")?.value || "").trim() || defaultName,
      valuationMode: matchedEst ? "auto" : "manual",
      estimatedValue: finalVal,
      loanBalance: loanVal,
      purchasePrice: pPrice,
      purchaseDate: pDate,
      asOf: (matchedEst && faLastEstimate.asOf) ? faLastEstimate.asOf : todayIso(),
      valuationSource: matchedEst ? faLastEstimate.valuationSource : "Manual valuation",
      valuationMeta: meta,
      history: (faLastEstimate && faLastEstimate.kind === faActiveKind && Array.isArray(faLastEstimate.history))
        ? faLastEstimate.history.map((pt, idx, arr) => idx === arr.length - 1 ? { date: pt.date, value: finalVal } : pt)
        : [{ date: todayIso(), value: finalVal }],
      includeInNetWorth: includeNw,
    };

    try {
      const saved = await saveFixedAssetUniversal(rawAsset);
      showToast(`${faEditingId ? "Updated" : "Added"} ${saved.name} (${fmtMoney(saved.netEquity, { compact: true })} equity)`, "ok", 3400);
      _resetFaForm();
      renderFixedAssetsView();
      fixedAssetsChart.draw(true);
    } catch (err) {
      _setFaFeedback(err.message || String(err), "err");
    }
  }

  function initFixedAssetsView() {
    if (faBound) return;
    faBound = true;

    // Populate car make datalist
    const mkDl = document.getElementById("fa-car-make-list");
    if (mkDl) {
      clearEl(mkDl);
      for (const mk of POPULAR_CAR_MAKES) mkDl.appendChild(el("option", { value: mk }));
    }

    document.querySelectorAll("#fa-kind-seg .seg-btn").forEach((btn) => {
      btn.addEventListener("click", () => {
        _setFaFormKind(btn.dataset.kind);
        _setFaFeedback("");
      });
    });

    const estBtn = document.getElementById("fa-estimate-btn");
    if (estBtn) estBtn.addEventListener("click", _runOnlineEstimate);

    const form = document.getElementById("fa-form");
    if (form) form.addEventListener("submit", _saveFixedAssetForm);

    const cancelBtn = document.getElementById("fa-cancel-edit-btn");
    if (cancelBtn) cancelBtn.addEventListener("click", _resetFaForm);

    const vinBtn = document.getElementById("fa-decode-vin-btn");
    if (vinBtn) {
      vinBtn.addEventListener("click", async () => {
        const vin = (document.getElementById("fa-vin")?.value || "").trim();
        if (vin.length !== 17) {
          _setFaFeedback("Enter a 17-character VIN to decode via NHTSA.", "err");
          return;
        }
        if (!APP.serverMode) {
          _setFaFeedback("VIN decoding via NHTSA requires local server mode (python3 serve_networth.py).", "err");
          return;
        }
        vinBtn.disabled = true;
        vinBtn.textContent = "Decoding…";
        try {
          const v = await decodeVinApi(vin);
          if (v) {
            const setV = (id, val) => { const n = document.getElementById(id); if (n && val) n.value = String(val); };
            setV("fa-car-year", v.year);
            setV("fa-car-make", v.make);
            setV("fa-car-model", v.model);
            showToast(`Decoded VIN: ${v.year} ${v.make} ${v.model}`, "ok", 3000);
            await _runOnlineEstimate();
          }
        } catch (err) {
          _setFaFeedback(err.message || String(err), "err");
        } finally {
          vinBtn.disabled = false;
          vinBtn.textContent = "Decode VIN";
        }
      });
    }

    const scheduleModelFetch = () => {
      if (faModelTimer) clearTimeout(faModelTimer);
      faModelTimer = setTimeout(_populateCarModelsDatalist, 280);
    };
    const mkInp = document.getElementById("fa-car-make");
    const yrInp = document.getElementById("fa-car-year");
    if (mkInp) mkInp.addEventListener("change", scheduleModelFetch);
    if (yrInp) yrInp.addEventListener("change", scheduleModelFetch);

    document.querySelectorAll("#assets-chart-mode .seg-btn").forEach((btn) => {
      btn.addEventListener("click", () => {
        APP.fixedAssetsChartMode = btn.dataset.mode === "by_asset" ? "by_asset" : "total";
        document.querySelectorAll("#assets-chart-mode .seg-btn").forEach((b) => b.classList.toggle("active", b === btn));
        fixedAssetsChart.draw(true);
      });
    });

    const refAllBtn = document.getElementById("fa-refresh-all-btn");
    if (refAllBtn) {
      refAllBtn.addEventListener("click", async () => {
        if (refAllBtn.disabled) return;
        refAllBtn.disabled = true;
        const orig = refAllBtn.textContent;
        refAllBtn.textContent = "Refreshing…";
        try {
          const res = await refreshFixedAssetsUniversal(null);
          showToast(`Refreshed ${res.updated || 0} fixed asset valuation(s)`, "ok", 3600);
          renderFixedAssetsView();
          fixedAssetsChart.draw(true);
        } catch (err) {
          showToast(`Refresh failed: ${err.message || err}`, "err", 4200);
        } finally {
          refAllBtn.disabled = false;
          refAllBtn.textContent = orig;
        }
      });
    }

    const globalIncChk = document.getElementById("fa-global-include-chk");
    if (globalIncChk) {
      globalIncChk.addEventListener("change", async () => {
        const on = await setGlobalIncludeFixedAssets(globalIncChk.checked);
        showToast(
          on ? "Fixed Assets included in Total Net Worth" : "Fixed Assets excluded — showing liquid Net Worth only",
          "info",
          2600
        );
      });
    }

    const kpiFaBtn = document.getElementById("kpi-fa-toggle-btn");
    if (kpiFaBtn) {
      kpiFaBtn.addEventListener("click", async () => {
        const on = await setGlobalIncludeFixedAssets(APP.includeFixedAssets === false);
        showToast(
          on ? "Fixed Assets included in Total Net Worth" : "Fixed Assets excluded — showing liquid Net Worth only",
          "info",
          2600
        );
      });
    }

    _setFaFormKind("house");
  }

  function renderFixedAssetsView() {
    const assets = (APP.vault && Array.isArray(APP.vault.fixedAssets)) ? APP.vault.fixedAssets : [];
    const totalNw = (APP.derived && APP.derived.kpis) ? APP.derived.kpis.totalNetWorth : 0;

    let grossSum = 0, loanSum = 0, equitySum = 0, includedEquitySum = 0, purchaseSum = 0, purchaseCoveredGross = 0;
    let houseCnt = 0, carCnt = 0, otherCnt = 0;
    const globalOn = APP.includeFixedAssets !== false;
    for (const a of assets) {
      const g = Number(a.estimatedValue || 0);
      const l = Number(a.loanBalance || 0);
      grossSum += g;
      loanSum += l;
      equitySum += (g - l);
      if (globalOn && a.includeInNetWorth !== false) includedEquitySum += (g - l);
      if (Number(a.purchasePrice || 0) > 0) {
        purchaseSum += Number(a.purchasePrice);
        purchaseCoveredGross += g;
      }
      if (a.kind === "house") houseCnt++;
      else if (a.kind === "car") carCnt++;
      else otherCnt++;
    }

    const globalChk = document.getElementById("fa-global-include-chk");
    if (globalChk) globalChk.checked = globalOn;
    const masterStat = document.getElementById("fa-master-status");
    if (masterStat) {
      masterStat.classList.toggle("off", !globalOn);
      masterStat.textContent = globalOn
        ? (assets.length ? `Included: ${fmtMoney(includedEquitySum, { signed: true, compact: true })}` : "Included in Total Net Worth")
        : "Excluded from Total Net Worth";
    }

    const setTxt = (id, text, cls = null) => {
      const n = document.getElementById(id);
      if (!n) return;
      n.textContent = nwTr(String(text));
      if (cls !== null) {
        n.classList.remove("pos", "neg");
        if (cls) n.classList.add(cls);
      }
    };

    const parts = [];
    if (houseCnt) parts.push(`${houseCnt} house${houseCnt === 1 ? "" : "s"}`);
    if (carCnt) parts.push(`${carCnt} vehicle${carCnt === 1 ? "" : "s"}`);
    if (otherCnt) parts.push(`${otherCnt} other`);
    setTxt("fa-kpi-gross", fmtMoney(grossSum, { compact: true }));
    setTxt("fa-kpi-gross-sub", parts.length ? parts.join(" • ") : "No fixed assets yet");

    setTxt("fa-kpi-loans", fmtMoney(loanSum, { compact: true }));
    setTxt("fa-kpi-loans-sub", loanSum > 0 ? "Deducted from net equity" : "$0 linked (or tracked in Accounts)");

    setTxt("fa-kpi-equity", fmtMoney(equitySum, { compact: true }));
    const sharePct = (globalOn && totalNw > 0) ? (includedEquitySum / totalNw) * 100 : 0;
    setTxt(
      "fa-kpi-equity-sub",
      globalOn ? `${sharePct.toFixed(1)}% of total net worth` : "Excluded from Total Net Worth"
    );

    if (purchaseSum > 0) {
      const gain = purchaseCoveredGross - purchaseSum;
      const gainPct = (gain / purchaseSum) * 100;
      setTxt("fa-kpi-gain", fmtMoney(gain, { signed: true, compact: true }), gain >= 0 ? "pos" : "neg");
      setTxt("fa-kpi-gain-sub", `${fmtPct(gainPct, { decimals: 1 })} vs ${fmtMoney(purchaseSum, { compact: true })} cost`);
    } else {
      setTxt("fa-kpi-gain", "--", "");
      setTxt("fa-kpi-gain-sub", "Add purchase price to track gain");
    }

    const refAllBtn = document.getElementById("fa-refresh-all-btn");
    if (refAllBtn) {
      refAllBtn.hidden = assets.filter((a) => a.kind === "house" || a.kind === "car").length === 0;
    }

    const pill = document.getElementById("fa-list-count");
    if (pill) pill.textContent = String(assets.length);

    const host = document.getElementById("fa-cards-list");
    if (!host) return;
    clearEl(host);

    if (!assets.length) {
      host.appendChild(el("div", { class: "fa-empty-state" }, [
        el("div", { class: "fa-empty-title", text: "Track Your House, Cars & Physical Property" }),
        el("div", { class: "fa-empty-sub", text: "Enter a US street address to pull live Zillow Research ZIP home estimates (with Redfin/Zillow cross-check links), or enter Year/Make/Model or VIN to value your car via NHTSA vPIC & market curves." }),
      ]));
      return;
    }

    const frag = document.createDocumentFragment();
    for (const a of assets) {
      const meta = a.valuationMeta || {};
      const badgeTxt = a.kind === "house" ? "House" : (a.kind === "car" ? "Vehicle" : (meta.category || "Asset"));
      const badgeCls = a.kind === "house" ? "cat-badge sell" : (a.kind === "car" ? "cat-badge buy" : "cat-badge");

      const subParts = [];
      if (a.kind === "house") {
        const addr = meta.standardizedAddress || meta.address;
        if (addr) subParts.push(isPrivacyOn() ? "••••" : addr);
        if (meta.bedrooms) subParts.push(`${meta.bedrooms}bd`);
        if (meta.sqft) subParts.push(`${Number(meta.sqft).toLocaleString("en-US")} sqft`);
      } else if (a.kind === "car") {
        if (meta.mileage) subParts.push(`${Number(meta.mileage).toLocaleString("en-US")} mi`);
        if (meta.condition) subParts.push(String(meta.condition).replace(/^./, (c) => c.toUpperCase()));
        if (meta.retainedPct) subParts.push(`${meta.retainedPct}% of MSRP`);
      }
      if (a.includeInNetWorth === false) subParts.push("Excluded individually");
      else if (!globalOn) subParts.push("Excluded by global switch");

      const gainNode = Number(a.purchasePrice || 0) > 0
        ? (() => {
            const g = Number(a.estimatedValue || 0) - Number(a.purchasePrice);
            const gp = (g / Number(a.purchasePrice)) * 100;
            return el("span", { class: `mono ${g >= 0 ? "pos" : "neg"}`, text: `${fmtMoney(g, { signed: true, compact: true })} (${fmtPct(gp, { decimals: 1 })})` });
          })()
        : null;

      const actions = [];
      const perAssetInp = el("input", {
        type: "checkbox",
        checked: a.includeInNetWorth !== false,
        onChange: async (ev) => {
          const checked = Boolean(ev.currentTarget.checked);
          await saveFixedAssetUniversal(Object.assign({}, a, { includeInNetWorth: checked }));
          showToast(`${fmtAccountName(a)} ${checked ? "included in" : "excluded from"} Net Worth`, "info", 2200);
        },
      });
      actions.push(el("label", {
        class: "nw-switch nw-switch-sm",
        title: "Include or exclude this individual asset from Net Worth",
      }, [
        perAssetInp,
        el("span", { class: "nw-switch-track", "aria-hidden": "true" }),
        el("span", { class: "nw-switch-label", text: "In NW" }),
      ]));
      if (a.kind === "house" || a.kind === "car") {
        actions.push(el("button", {
          type: "button",
          class: "btn-ghost btn-sm fa-act-btn",
          text: "Refresh",
          title: "Pull latest online market estimate",
          onClick: async (ev) => {
            const b = ev.currentTarget;
            b.disabled = true;
            b.textContent = "…";
            try {
              await refreshFixedAssetsUniversal(a.id);
              showToast(`Updated ${fmtAccountName(a)}`, "ok", 2600);
            } catch (err) {
              showToast(`Refresh failed: ${err.message || err}`, "err", 3600);
            } finally {
              b.disabled = false;
              b.textContent = "Refresh";
            }
          },
        }));
      }
      if (meta.redfinUrl) {
        actions.push(el("a", { href: meta.redfinUrl, target: "_blank", rel: "noopener noreferrer", class: "btn-ghost btn-sm fa-act-btn", text: "Redfin ↗" }));
      } else if (meta.kbbUrl) {
        actions.push(el("a", { href: meta.kbbUrl, target: "_blank", rel: "noopener noreferrer", class: "btn-ghost btn-sm fa-act-btn", text: "KBB ↗" }));
      }
      actions.push(el("button", {
        type: "button",
        class: "btn-ghost btn-sm fa-act-btn",
        text: "Edit",
        onClick: () => _loadAssetIntoForm(a),
      }));
      actions.push(el("button", {
        type: "button",
        class: "btn-ghost btn-sm fa-act-btn neg",
        text: "Delete",
        onClick: async () => {
          await deleteFixedAssetUniversal(a.id);
          if (faEditingId === a.id) _resetFaForm();
          showToast(`Removed ${fmtAccountName(a)}`, "info", 2400);
        },
      }));

      const isExcluded = !globalOn || a.includeInNetWorth === false;
      const card = el("div", { class: `fa-item-card${isExcluded ? " excluded" : ""}` }, [
        el("div", { class: "fa-item-main" }, [
          el("div", { class: "fa-item-head" }, [
            el("span", { class: badgeCls, text: badgeTxt }),
            el("span", { class: "fa-item-name", text: fmtAccountName(a) }),
          ]),
          subParts.length ? el("div", { class: "fa-item-sub", text: subParts.join(" • ") }) : null,
          el("div", { class: "fa-item-meta" }, [
            el("span", { text: a.valuationSource || "Manual valuation" }),
            gainNode ? el("span", { text: " • " }) : null,
            gainNode,
          ]),
        ]),
        el("div", { class: "fa-item-right" }, [
          el("div", { class: "fa-item-vals" }, [
            el("div", { class: "fa-item-eq", text: fmtMoney(a.netEquity, { decimals: 0 }) }),
            Number(a.loanBalance || 0) > 0
              ? el("div", { class: "fa-item-loan", text: `Gross ${fmtMoney(a.estimatedValue, { compact: true })} − Loan ${fmtMoney(a.loanBalance, { compact: true })}` })
              : el("div", { class: "fa-item-loan", text: `As of ${fmtShortDate(a.asOf)}` }),
          ]),
          el("div", { class: "fa-item-actions" }, actions),
        ]),
      ]);
      frag.appendChild(card);
    }
    host.appendChild(frag);
  }
