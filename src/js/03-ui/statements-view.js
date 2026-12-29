  // --- Statements Archive, Detail Modal & Manual Balance/Statement Entry ---
  function initStatementsView() {
    const addBtn = document.getElementById("add-snapshot-btn");
    const uploadBtn = document.getElementById("stmt-upload-btn");
    const form = document.getElementById("snapshot-form");

    if (addBtn) {
      addBtn.addEventListener("click", () => openSnapshotModal());
    }
    if (uploadBtn) {
      uploadBtn.addEventListener("click", () => openModal("sync-modal"));
    }

    if (form) {
      form.addEventListener("submit", async (e) => {
        e.preventDefault();
        const dateIso = document.getElementById("snap-date").value;
        const acctSel = document.getElementById("snap-account").value;
        const newAcctName = document.getElementById("snap-new-acct").value.trim();
        const newInstEl = document.getElementById("snap-new-inst");
        const newInstName = newInstEl ? newInstEl.value.trim() : "";
        const begVal = Number(document.getElementById("snap-beg").value || 0);
        const endVal = Number(document.getElementById("snap-end").value);
        const addVal = Number(document.getElementById("snap-add").value || 0);
        const wdrVal = Number(document.getElementById("snap-wdr").value || 0);
        const divVal = Number(document.getElementById("snap-div").value || 0);

        if (!dateIso || !Number.isFinite(endVal)) {
          showToast("Please provide a valid date and ending balance.", "err");
          return;
        }

        if (APP.vault.isDemo) {
          const savedSettings = Object.assign({}, APP.vault.settings);
          APP.vault = createEmptyVault();
          APP.vault.settings = savedSettings;
        }

        let acctId = acctSel;
        let acctName = "";
        if (newAcctName || acctSel === "__NEW__") {
          acctName = newAcctName || "Account";
          acctId = normalizeAccountId("", acctName);
          const { type, taxBucket } = classifyAccountType(acctName);
          const inst = normalizeInstitutionName(newInstName || inferInstitutionClient(acctName, "Manual"), "Manual");
          APP.vault.accounts[acctId] = {
            id: acctId,
            number: acctId,
            maskedNumber: maskAccountNumber(acctId),
            name: acctName,
            type,
            taxBucket,
            institution: inst,
            currentValue: endVal,
            cashValue: 0,
            investedValue: endVal,
            costBasis: endVal,
            dayGain: 0,
            totalGain: 0,
            asOf: dateIso,
          };
        } else {
          const existing = APP.vault.accounts[acctId];
          acctName = existing ? existing.name : acctId;
          if (existing && (!existing.asOf || dateIso >= existing.asOf)) {
            existing.currentValue = endVal;
            existing.asOf = dateIso;
          }
        }

        const chgVal = +(endVal - (begVal || endVal) - addVal + Math.abs(wdrVal)).toFixed(2);
        const stmtId = `man_${hashString(dateIso + "|" + acctId + "|" + endVal).slice(0, 10)}`;

        APP.vault.balanceHistory = (APP.vault.balanceHistory || []).filter(
          (p) => !(p.date === dateIso && p.accountId === acctId)
        );
        APP.vault.balanceHistory.push({
          date: dateIso,
          accountId: acctId,
          balance: +endVal.toFixed(2),
          source: "manual",
        });
        APP.vault.balanceHistory.sort((a, b) => (a.date < b.date ? -1 : a.date > b.date ? 1 : a.accountId.localeCompare(b.accountId)));

        APP.vault.statements = APP.vault.statements || [];
        APP.vault.statements.unshift({
          id: stmtId,
          filename: `Manual_${dateIso}_${acctName}.entry`,
          periodStart: dateIso.slice(0, 8) + "01",
          periodEnd: dateIso,
          month: dateIso.slice(0, 7),
          pageCount: 0,
          beginningValue: +(begVal || endVal).toFixed(2),
          additions: +addVal.toFixed(2),
          withdrawals: wdrVal ? +(-Math.abs(wdrVal)).toFixed(2) : 0,
          changeInValue: chgVal,
          endingValue: +endVal.toFixed(2),
          dividends: +divVal.toFixed(2),
          interest: 0,
          realizedGainLoss: 0,
          accounts: [{
            accountId: acctId,
            accountName: acctName,
            accountNumber: maskAccountNumber(acctId),
            beginningValue: +(begVal || endVal).toFixed(2),
            additions: +addVal.toFixed(2),
            withdrawals: wdrVal ? +(-Math.abs(wdrVal)).toFixed(2) : 0,
            changeInValue: chgVal,
            endingValue: +endVal.toFixed(2),
          }],
          hasPdf: false,
          parsedOk: true,
          textPreview: `Manual balance entry for ${acctName} as of ${dateIso}.`,
          importedAt: new Date().toISOString().replace(/\.\d+Z$/, "Z"),
        });
        APP.vault.statements.sort((a, b) => (b.periodEnd || "").localeCompare(a.periodEnd || ""));
        APP.vault.isDemo = false;

        await persistVault({ replaceFull: true });
        notify("manual-snapshot");
        closeModal("snapshot-modal");
        showToast(`Saved balance snapshot (${fmtShortDate(dateIso)})`, "ok");
      });
    }
  }

  function openSnapshotModal() {
    const sel = document.getElementById("snap-account");
    const dtIn = document.getElementById("snap-date");
    if (dtIn && !dtIn.value) dtIn.value = todayIso();
    if (sel) {
      clearEl(sel);
      for (const a of (APP.derived && APP.derived.allAccounts) || []) {
        const dispNum = fmtAccountNumber(a.maskedNumber);
        sel.appendChild(el("option", { value: a.id, text: `${fmtAccountName(a)} (${institutionShort(a.institution)}${dispNum ? ` • ${dispNum}` : ""})` }));
      }
      sel.appendChild(el("option", { value: "__NEW__", text: "+ Create New Account..." }));
    }
    openModal("snapshot-modal");
  }

  function renderStatementsView() {
    const tbody = document.getElementById("stmt-tbody");
    const pill = document.getElementById("stmt-count-pill");
    if (!tbody || !APP.derived) return;

    const stmts = APP.derived.statements || [];
    if (pill) pill.textContent = String(stmts.length);
    clearEl(tbody);

    if (!stmts.length) {
      tbody.appendChild(el("tr", {}, [
        el("td", { colspan: 9, class: "table-empty-cell", text: "No monthly statements yet. Drop Consolidated Statement PDFs into ./imports or click 'Import Statement PDFs'." }),
      ]));
      return;
    }

    const frag = document.createDocumentFragment();
    for (const st of stmts) {
      const inc = (st.dividends || 0) + (st.interest || 0);
      const tr = el("tr", {
        class: "clickable-row",
        onClick: () => openStatementDetail(st),
      }, [
        el("td", {}, [
          el("div", { class: "sym-cell" }, [
            el("span", { class: "sym-ticker", text: fmtMonthLabel(st.month || (st.periodEnd || "").slice(0, 7)) }),
            el("span", { class: "sym-desc", text: `${fmtShortDate(st.periodStart)} – ${fmtShortDate(st.periodEnd)}` }),
          ]),
        ]),
        el("td", { text: `${(st.accounts || []).length} account${(st.accounts || []).length === 1 ? "" : "s"}` }),
        el("td", { class: "num", text: fmtMoney(st.beginningValue) }),
        el("td", { class: "num pos", text: st.additions ? fmtMoney(st.additions, { signed: true }) : "$0.00" }),
        el("td", { class: `num ${st.withdrawals ? "neg" : "muted"}`, text: st.withdrawals ? fmtMoney(st.withdrawals, { signed: true }) : "$0.00" }),
        el("td", { class: `num ${(st.changeInValue || 0) >= 0 ? "pos" : "neg"}`, text: fmtMoney(st.changeInValue || 0, { signed: true }) }),
        el("td", { class: "num pos", text: fmtMoney(inc) }),
        el("td", { class: "num", style: { fontWeight: "700" }, text: fmtMoney(st.endingValue) }),
        el("td", {}, [
          st.hasPdf && APP.serverMode
            ? el("span", { class: "cat-badge buy", text: "Archived PDF ↗" })
            : el("span", { class: "cat-badge", text: st.filename.endsWith(".entry") ? "Manual" : "Parsed" }),
        ]),
      ]);
      frag.appendChild(tr);
    }
    tbody.appendChild(frag);
  }

  function openStatementDetail(st) {
    const title = document.getElementById("stmt-detail-title");
    const sub = document.getElementById("stmt-detail-sub");
    const pdfLink = document.getElementById("stmt-open-pdf-link");
    const body = document.getElementById("stmt-detail-body");
    if (!body) return;

    if (title) title.textContent = `Statement — ${fmtMonthLabel(st.month || (st.periodEnd || "").slice(0, 7))}`;
    if (sub) sub.textContent = `${st.filename} • ${fmtShortDate(st.periodStart)} to ${fmtShortDate(st.periodEnd)}${st.pageCount ? ` • ${st.pageCount} pages` : ""}`;
    if (pdfLink) {
      if (st.hasPdf && APP.serverMode) {
        pdfLink.href = `/api/statements/${encodeURIComponent(st.id)}.pdf`;
        pdfLink.hidden = false;
      } else {
        pdfLink.hidden = true;
      }
    }

    clearEl(body);
    const tbl = el("table", { class: "data-table" }, [
      el("thead", {}, [
        el("tr", {}, [
          el("th", { text: "Account" }),
          el("th", { text: "Number" }),
          el("th", { class: "num", text: "Beginning" }),
          el("th", { class: "num", text: "Additions" }),
          el("th", { class: "num", text: "Withdrawals" }),
          el("th", { class: "num", text: "Market Change" }),
          el("th", { class: "num", text: "Ending" }),
        ]),
      ]),
      el("tbody", {}, (st.accounts || []).map((a) => el("tr", {}, [
        el("td", { style: { fontWeight: "600" }, text: fmtAccountName(a.accountId, a.accountName) }),
        el("td", { class: "mono muted", text: fmtAccountNumber(a.accountNumber) || "--" }),
        el("td", { class: "num", text: fmtMoney(a.beginningValue) }),
        el("td", { class: "num pos", text: fmtMoney(a.additions || 0, { signed: true }) }),
        el("td", { class: "num neg", text: a.withdrawals ? fmtMoney(a.withdrawals, { signed: true }) : "$0.00" }),
        el("td", { class: `num ${(a.changeInValue || 0) >= 0 ? "pos" : "neg"}`, text: fmtMoney(a.changeInValue || 0, { signed: true }) }),
        el("td", { class: "num", style: { fontWeight: "700" }, text: fmtMoney(a.endingValue) }),
      ]))),
    ]);
    body.appendChild(tbl);

    if (st.textPreview) {
      if (isPrivacyOn()) {
        body.appendChild(el("div", { class: "muted", style: { marginTop: "10px", fontSize: "12px" }, text: "Statement text preview hidden in Privacy Mode." }));
      } else {
        body.appendChild(el("pre", { class: "stmt-preview-pre", text: st.textPreview }));
      }
    }
    openModal("stmt-detail-modal");
  }
