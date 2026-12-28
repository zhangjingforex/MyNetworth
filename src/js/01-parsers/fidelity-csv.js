  // --- Client-Side Fidelity CSV Parsers & Vault Merger (enables 100% offline file:// mode) ---
  const FILE_ACCT_RE = /(?:Account[_-]?|Acct[_-]?)([A-Z0-9]{4,14})/i;

  function findCsvHeader(table, requiredGroups) {
    const limit = Math.min(table.length, 40);
    for (let i = 0; i < limit; i++) {
      const cols = table[i].map((c) => String(c || "").trim().toLowerCase());
      if (!cols.some(Boolean)) continue;
      let ok = true;
      for (const grp of requiredGroups) {
        const hit = cols.some((col) => grp.some((n) => col === n || col.startsWith(n + " ")));
        if (!hit) { ok = false; break; }
      }
      if (ok) return i;
    }
    return -1;
  }

  function findCsvCol(hdr, ...names) {
    for (const nm of names) {
      const idx = hdr.findIndex((h) => h === nm);
      if (idx >= 0) return idx;
    }
    for (const nm of names) {
      const idx = hdr.findIndex((h) => h.startsWith(nm + " ") || h.startsWith(nm + "("));
      if (idx >= 0) return idx;
    }
    for (const nm of names) {
      const idx = hdr.findIndex((h) => h.includes(nm));
      if (idx >= 0) return idx;
    }
    return -1;
  }

  function cell(row, idx) {
    return (idx < 0 || !row || idx >= row.length) ? "" : String(row[idx] || "").trim();
  }

  function extractSnapshotDate(table, filename) {
    const start = Math.max(0, table.length - 25);
    for (let i = table.length - 1; i >= start; i--) {
      const joined = (table[i] || []).filter(Boolean).join(" ");
      if (/date downloaded|as of/i.test(joined)) {
        const iso = parseDateIso(joined);
        if (iso) return iso;
      }
    }
    return parseDateIso(filename) || todayIso();
  }

  function classifyActionClient(actionRaw, symbol, amount) {
    const act = String(actionRaw || "").toUpperCase().trim();
    const sym = String(symbol || "").replace(/\*+$/, "").trim().toUpperCase();
    const isMm = MONEY_MARKET_SET.has(sym)
      || sym.startsWith("FDIC")
      || /\((?:SPAXX|FDRXX|FCASH|FZFXX|FDLXX|SPRXX)\)/.test(act)
      || act.includes("FIDELITY GOVERNMENT MONEY MARKET")
      || act.includes("FDIC INSURED DEPOSIT")
      || act.includes("CORE ACCOUNT");

    if (act.includes("DIVIDEND RECEIVED") || act.startsWith("DIVIDEND") || act.includes("CASH DIVIDEND")) return { category: "dividend", isSweep: false };
    if (act.includes("CAP GAIN")) return { category: "cap_gain", isSweep: false };
    if (act.includes("INTEREST EARNED") || act.startsWith("INTEREST") || act.includes("CREDIT INTEREST")) return { category: "interest", isSweep: false };
    if (act.includes("REINVESTMENT")) return { category: isMm ? "sweep_buy" : "reinvestment", isSweep: isMm };
    if (act.includes("YOU BOUGHT") || act.startsWith("BUY ") || act === "BUY" || act.includes("BOUGHT TO COVER")) {
      if (isMm) return { category: "sweep_buy", isSweep: true };
      if (act.includes("TO COVER") || act.includes("COVER SHORT")) return { category: "trade_cover", isSweep: false };
      return { category: "trade_buy", isSweep: false };
    }
    if (act.includes("YOU SOLD") || act.startsWith("SELL ") || act === "SELL" || act.includes("SOLD SHORT")) {
      if (isMm) return { category: "sweep_sell", isSweep: true };
      if (act.includes("SHORT")) return { category: "trade_short", isSweep: false };
      return { category: "trade_sell", isSweep: false };
    }
    if (/FOREIGN TAX|TAX WITHHELD|WITHHOLDING|\bIRS\b/.test(act)) return { category: "tax", isSweep: false };
    if (/FEE CHARGED|ADVISORY FEE|MARGIN INTEREST|COMMISSION|SERVICE FEE|WIRE FEE/.test(act)) return { category: "fee", isSweep: false };
    if (/TRANSFERRED FROM|JOURNALED FROM|TOA RECEIVED|ROLLOVER RECEIVED|INTERNAL TRANSFER IN/.test(act)) return { category: "transfer_in", isSweep: false };
    if (/TRANSFERRED TO|JOURNALED TO|TOA DELIVERED|INTERNAL TRANSFER OUT/.test(act)) return { category: "transfer_out", isSweep: false };
    if (/ELECTRONIC FUNDS TRANSFER RECEIVED|EFT RECEIVED|DIRECT DEPOSIT|CONTRIBUTION|EMPLOYER|WIRE RECEIVED|CHECK RECEIVED|DEPOSIT/.test(act)) return { category: "contribution", isSweep: false };
    if (/ELECTRONIC FUNDS TRANSFER PAID|EFT PAID|WITHDRAWAL|CHECK PAID|BILL PAY|DEBIT CARD|ATM|WIRE SENT|DISTRIBUTION/.test(act)) return { category: "withdrawal", isSweep: false };
    if (/SPLIT|MERGER|EXCHANGE|SPINOFF|NAME CHANGE|CUSIP/.test(act)) return { category: "corporate_action", isSweep: false };
    if (amount > 0 && act.includes("RECEIVED")) return { category: "contribution", isSweep: false };
    if (amount < 0 && (act.includes("PAID") || act.includes("WITHDRAW"))) return { category: "withdrawal", isSweep: false };
    return { category: "other", isSweep: isMm };
  }

  function isWideBalancesTableClient(table) {
    const limit = Math.min(table.length, 25);
    for (let i = 0; i < limit; i++) {
      const cols = table[i].map((c) => String(c || "").trim().toLowerCase());
      if (cols.length < 3) continue;
      if (!["date", "as of date", "month", "period", "day"].includes(cols[0])) continue;
      if (cols.slice(1).filter(Boolean).length < 2) continue;
      if (cols.some((c) => ["action", "amount", "amount ($)", "category", "symbol", "ticker", "description"].includes(c))) continue;
      for (let r = i + 1; r < Math.min(table.length, i + 12); r++) {
        const row = table[r];
        if (!row || row.length < 3) continue;
        if (parseDateIso(row[0])) {
          const numCnt = row.slice(1).filter((cell) => Number.isFinite(parseNumber(cell))).length;
          if (numCnt >= 2) return i;
        }
      }
    }
    return -1;
  }

  function parseFidelityCsvClient(filename, text) {
    const table = parseCsvRfc4180(text);
    const posHdr = findCsvHeader(table, [["symbol", "ticker"], ["current value", "market value", "value"]]);
    if (posHdr >= 0) return parsePositionsCsvClient(table, posHdr, filename, text);

    const actHdr = findCsvHeader(table, [["run date", "trade date", "date"], ["action", "transaction", "activity"]]);
    if (actHdr >= 0) return parseActivityCsvClient(table, actHdr, filename, text);

    const empTxHdr = findCsvHeader(table, [["date"], ["account", "account name"], ["amount"], ["category", "description", "tags"]]);
    if (empTxHdr >= 0) return parseEmpowerTransactionsCsvClient(table, empTxHdr, filename, text);

    const bofaCardHdr = findCsvHeader(table, [["posted date"], ["payee"], ["amount"]]);
    if (bofaCardHdr >= 0) return parseBofaCardCsvClient(table, bofaCardHdr, filename, text);

    const bofaBankHdr = findCsvHeader(table, [["date"], ["description"], ["amount"], ["running bal.", "running bal", "running balance"]]);
    if (bofaBankHdr >= 0) return parseBofaBankCsvClient(table, bofaBankHdr, filename, text);

    const citiHdr = findCsvHeader(table, [["date"], ["description"], ["debit"], ["credit"]]);
    if (citiHdr >= 0) return parseCitiCsvClient(table, citiHdr, filename, text);

    const wideHdr = isWideBalancesTableClient(table);
    if (wideHdr >= 0) return parseEmpowerWideBalancesCsvClient(table, wideHdr, filename, text);

    const balHdr = findCsvHeader(table, [["date", "as of date", "month"], ["balance", "ending value", "ending balance", "account value", "net worth", "total value", "value"]]);
    if (balHdr >= 0) return parseBalancesCsvClient(table, balHdr, filename, text);

    throw new Error(`Unrecognized CSV format for "${filename}". Expected Fidelity, Bank of America, Citi, or Empower CSV.`);
  }

  function parsePositionsCsvClient(table, hdrIdx, filename, rawText) {
    const hdr = table[hdrIdx].map((c) => String(c || "").trim().toLowerCase());
    const iAcctNum = findCsvCol(hdr, "account number", "account #");
    const iAcctName = findCsvCol(hdr, "account name", "account");
    const iSym = findCsvCol(hdr, "symbol", "ticker");
    const iDesc = findCsvCol(hdr, "description", "security description", "name");
    const iQty = findCsvCol(hdr, "quantity", "shares", "qty");
    const iLast = findCsvCol(hdr, "last price", "price");
    const iLastChg = findCsvCol(hdr, "last price change");
    const iVal = findCsvCol(hdr, "current value", "market value", "value");
    const iDayGl = findCsvCol(hdr, "today's gain/loss dollar", "day gain/loss dollar", "today's gain/loss $");
    const iDayPct = findCsvCol(hdr, "today's gain/loss percent", "day gain/loss percent", "today's gain/loss %");
    const iTotGl = findCsvCol(hdr, "total gain/loss dollar", "unrealized gain/loss", "total gain/loss $");
    const iTotPct = findCsvCol(hdr, "total gain/loss percent", "total gain/loss %");
    const iPctAcct = findCsvCol(hdr, "percent of account", "% of account");
    const iCost = findCsvCol(hdr, "cost basis total", "cost basis");
    const iAvgCost = findCsvCol(hdr, "average cost basis", "avg cost");
    const iType = findCsvCol(hdr, "type");

    const snapDate = extractSnapshotDate(table, filename);
    const fileMatch = FILE_ACCT_RE.exec(filename || "");
    const fileAcctHint = fileMatch ? fileMatch[1] : "";
    const cell = (row, idx) => (idx >= 0 && idx < row.length ? String(row[idx] || "").trim() : "");

    const accounts = {};
    const positions = [];

    for (let r = hdrIdx + 1; r < table.length; r++) {
      const row = table[r];
      if (!row || row.length < 3) continue;
      const first = String(row[0] || "").trim().toLowerCase();
      if (first.startsWith("the data and information") || first.startsWith("date downloaded")) break;

      const acctNum = cell(row, iAcctNum) || fileAcctHint;
      const acctName = cell(row, iAcctName) || (acctNum ? `Fidelity ${acctNum}` : "Fidelity Account");
      const rawSym = cell(row, iSym);
      const desc = cell(row, iDesc);
      let curVal = parseNumber(cell(row, iVal));
      let qty = parseNumber(cell(row, iQty));

      if (!rawSym && !desc) continue;
      if (/^account total/i.test(rawSym) || /^account total/i.test(desc)) continue;
      if (!Number.isFinite(curVal) && !Number.isFinite(qty)) continue;

      const isPending = /pending activity/i.test(rawSym) || /pending activity/i.test(desc);
      let isCoreCash = rawSym.endsWith("**") || isPending;
      let cleanSym = isPending ? "PENDING" : rawSym.replace(/\*+$/, "").trim().toUpperCase();
      if (!cleanSym) { cleanSym = "CASH"; isCoreCash = true; }
      if (MONEY_MARKET_SET.has(cleanSym) || cleanSym.startsWith("FDIC")) isCoreCash = true;

      let lastPx = parseNumber(cell(row, iLast));
      const lastChg = parseNumber(cell(row, iLastChg)) || 0;
      const dayGl = parseNumber(cell(row, iDayGl)) || 0;
      const dayPct = parseNumber(cell(row, iDayPct));
      let totGl = parseNumber(cell(row, iTotGl));
      let totPct = parseNumber(cell(row, iTotPct));
      const pctAcct = parseNumber(cell(row, iPctAcct));
      let costBasis = parseNumber(cell(row, iCost));
      let avgCost = parseNumber(cell(row, iAvgCost));
      const posType = cell(row, iType) || "Cash";

      if (!Number.isFinite(curVal)) curVal = (Number.isFinite(qty) ? qty : 0) * (Number.isFinite(lastPx) ? lastPx : 1);
      if (isCoreCash) {
        if (!Number.isFinite(qty)) qty = curVal;
        if (!Number.isFinite(lastPx)) lastPx = 1;
        if (!Number.isFinite(costBasis)) costBasis = curVal;
        if (!Number.isFinite(totGl)) totGl = 0;
      } else {
        if (!Number.isFinite(costBasis) && Number.isFinite(totGl)) costBasis = curVal - totGl;
        if (!Number.isFinite(totGl) && Number.isFinite(costBasis)) totGl = curVal - costBasis;
        if (!Number.isFinite(avgCost) && Number.isFinite(costBasis) && Number.isFinite(qty) && Math.abs(qty) > 1e-8) avgCost = costBasis / qty;
        if (!Number.isFinite(totPct) && Number.isFinite(costBasis) && Math.abs(costBasis) > 1e-6 && Number.isFinite(totGl)) totPct = (totGl / Math.abs(costBasis)) * 100;
      }

      const acctId = normalizeAccountId(acctNum, acctName);
      const { type, taxBucket } = classifyAccountType(acctName, acctNum);
      const assetClass = isCoreCash ? "Cash & Core" : classifyAssetClass(cleanSym, desc, posType);

      if (!accounts[acctId]) {
        accounts[acctId] = {
          id: acctId,
          number: acctNum || acctId,
          maskedNumber: maskAccountNumber(acctNum || acctId),
          name: acctName,
          type,
          taxBucket,
          institution: "Fidelity",
          currentValue: 0,
          cashValue: 0,
          investedValue: 0,
          costBasis: 0,
          dayGain: 0,
          dayGainSource: "broker",
          totalGain: 0,
          asOf: snapDate,
        };
      }
      const a = accounts[acctId];
      a.currentValue = +(a.currentValue + curVal).toFixed(2);
      if (isCoreCash || assetClass === "Cash & Core") a.cashValue = +(a.cashValue + curVal).toFixed(2);
      else a.investedValue = +(a.investedValue + curVal).toFixed(2);
      a.costBasis = +(a.costBasis + (Number.isFinite(costBasis) ? costBasis : curVal)).toFixed(2);
      a.dayGain = +(a.dayGain + dayGl).toFixed(2);
      a.totalGain = +(a.totalGain + (Number.isFinite(totGl) ? totGl : 0)).toFixed(2);

      positions.push({
        accountId: acctId,
        accountName: acctName,
        symbol: cleanSym,
        description: desc || cleanSym,
        quantity: Number.isFinite(qty) ? +qty.toFixed(6) : 0,
        lastPrice: Number.isFinite(lastPx) ? +lastPx.toFixed(4) : 0,
        lastPriceChange: +lastChg.toFixed(4),
        currentValue: +curVal.toFixed(2),
        dayGain: +dayGl.toFixed(2),
        dayGainPct: Number.isFinite(dayPct) ? +dayPct.toFixed(2) : 0,
        dayGainSource: "broker",
        totalGain: Number.isFinite(totGl) ? +totGl.toFixed(2) : 0,
        totalGainPct: Number.isFinite(totPct) ? +totPct.toFixed(2) : 0,
        percentOfAccount: Number.isFinite(pctAcct) ? +pctAcct.toFixed(2) : null,
        costBasis: Number.isFinite(costBasis) ? +costBasis.toFixed(2) : +curVal.toFixed(2),
        avgCost: Number.isFinite(avgCost) ? +avgCost.toFixed(4) : 0,
        holdingType: posType,
        assetClass,
        isCoreCash,
        asOf: snapDate,
      });
    }

    if (!positions.length) throw new Error("No position rows found in CSV.");

    // Net negative Pending Activity (unsettled intraday T+1 buys) against positive core cash
    // per account so Holdings Treemap/Table never shows phantom unsettled SPAXX/FDIC cash.
    const posByAid = new Map();
    for (const p of positions) {
      if (!posByAid.has(p.accountId)) posByAid.set(p.accountId, []);
      posByAid.get(p.accountId).push(p);
    }
    const cleanedPositions = [];
    const updatedAtIso = new Date().toISOString().replace(/\.\d+Z$/, "Z");
    for (const [aid, acctPos] of posByAid.entries()) {
      let negPending = 0;
      for (const p of acctPos) {
        if (p.symbol === "PENDING" && Number(p.currentValue || 0) < -0.005) {
          negPending += -Number(p.currentValue || 0);
        }
      }
      negPending = +negPending.toFixed(2);
      let finalPos = acctPos;
      if (negPending > 0.005) {
        let rem = negPending;
        const nextPos = [];
        for (const p of acctPos) {
          if (p.symbol === "PENDING" && Number(p.currentValue || 0) < -0.005) continue;
          const cv = Number(p.currentValue || 0);
          if (rem > 0.005 && p.isCoreCash && cv > 0) {
            const take = Math.min(cv, rem);
            const newCv = +(cv - take).toFixed(2);
            rem = +(rem - take).toFixed(2);
            if (newCv > 0.005) {
              const px = Number(p.lastPrice || 1) || 1;
              p.currentValue = newCv;
              p.quantity = +(newCv / px).toFixed(6);
              p.costBasis = newCv;
              nextPos.push(p);
            }
          } else {
            nextPos.push(p);
          }
        }
        if (rem > 0.005) {
          const rv = +(-rem).toFixed(2);
          nextPos.push({
            accountId: aid,
            accountName: accounts[aid].name,
            symbol: "PENDING",
            description: "Pending Activity (Unsettled Debit)",
            quantity: rv,
            lastPrice: 1,
            lastPriceChange: 0,
            currentValue: rv,
            dayGain: 0,
            dayGainPct: 0,
            dayGainSource: "broker",
            totalGain: 0,
            totalGainPct: 0,
            percentOfAccount: null,
            costBasis: rv,
            avgCost: 1,
            holdingType: "Cash",
            assetClass: "Cash & Core",
            isCoreCash: true,
            asOf: snapDate,
          });
        }
        finalPos = nextPos;
      }
      const tot = accounts[aid].currentValue;
      for (const p of finalPos) {
        if (p.percentOfAccount === null || negPending > 0.005) {
          p.percentOfAccount = tot ? +((p.currentValue / tot) * 100).toFixed(2) : 0;
        }
      }
      accounts[aid].positionsSource = "positions_csv";
      accounts[aid].positionsUpdatedAt = updatedAtIso;
      cleanedPositions.push(...finalPos);
    }
    positions.length = 0;
    positions.push(...cleanedPositions);

    const balanceHistory = Object.values(accounts).map((a) => ({
      date: snapDate,
      accountId: a.id,
      balance: a.currentValue,
      cash: a.cashValue,
      invested: a.investedValue,
      source: "positions_csv",
    }));

    return {
      kind: "positions_csv",
      filename,
      sha256: hashString(rawText),
      sizeBytes: rawText.length,
      asOf: snapDate,
      accounts,
      positions,
      balanceHistory,
    };
  }

  function parseActivityCsvClient(table, hdrIdx, filename, rawText) {
    const hdr = table[hdrIdx].map((c) => String(c || "").trim().toLowerCase());
    const iDate = findCsvCol(hdr, "run date", "trade date", "date");
    const iAcctName = findCsvCol(hdr, "account", "account name");
    const iAcctNum = findCsvCol(hdr, "account number", "account #");
    const iAct = findCsvCol(hdr, "action", "transaction", "activity");
    const iSym = findCsvCol(hdr, "symbol", "ticker");
    const iDesc = findCsvCol(hdr, "description", "security description");
    const iType = findCsvCol(hdr, "type");
    const iQty = findCsvCol(hdr, "quantity", "shares", "qty");
    const iPx = findCsvCol(hdr, "price ($)", "price");
    const iComm = findCsvCol(hdr, "commission ($)", "commission");
    const iFee = findCsvCol(hdr, "fees ($)", "fees", "fee");
    const iAccr = findCsvCol(hdr, "accrued interest ($)", "accrued interest");
    const iAmt = findCsvCol(hdr, "amount ($)", "amount", "net amount");
    const iCashBal = findCsvCol(hdr, "cash balance ($)", "cash balance");
    const iSettle = findCsvCol(hdr, "settlement date");

    const fileMatch = FILE_ACCT_RE.exec(filename || "");
    const fileAcctHint = fileMatch ? fileMatch[1] : "";
    const cell = (row, idx) => (idx >= 0 && idx < row.length ? String(row[idx] || "").trim() : "");

    const accounts = {};
    const transactions = [];
    const sigOcc = new Map();

    for (let r = hdrIdx + 1; r < table.length; r++) {
      const row = table[r];
      if (!row || row.length < 3) continue;
      const isoDate = parseDateIso(cell(row, iDate));
      if (!isoDate) continue;

      const acctRaw = cell(row, iAcctName);
      let acctNum = cell(row, iAcctNum);
      if (!acctNum && acctRaw) {
        const mIn = /\b([A-Z]\d{6,10}|\d{7,10})\b/.exec(acctRaw);
        if (mIn) acctNum = mIn[1];
      }
      if (!acctNum) acctNum = fileAcctHint;
      const acctName = acctRaw || (acctNum ? `Fidelity ${acctNum}` : "Fidelity Account");
      const acctId = normalizeAccountId(acctNum, acctName);
      const { type, taxBucket } = classifyAccountType(acctName, acctNum);

      if (!accounts[acctId]) {
        accounts[acctId] = {
          id: acctId,
          number: acctNum || acctId,
          maskedNumber: maskAccountNumber(acctNum || acctId),
          name: acctName,
          type,
          taxBucket,
          institution: "Fidelity",
        };
      }

      const actRaw = cell(row, iAct);
      const symRaw = cell(row, iSym).toUpperCase().replace(/^\$/, "").replace(/\*+$/, "");
      const descRaw = cell(row, iDesc);
      const qty = parseNumber(cell(row, iQty)) || 0;
      const price = parseNumber(cell(row, iPx)) || 0;
      const comm = parseNumber(cell(row, iComm)) || 0;
      const fee = parseNumber(cell(row, iFee)) || 0;
      const accr = parseNumber(cell(row, iAccr)) || 0;
      const amtParsed = parseNumber(cell(row, iAmt));
      const amount = Number.isFinite(amtParsed) ? amtParsed : 0;
      const cashBalParsed = parseNumber(cell(row, iCashBal));
      const settleIso = parseDateIso(cell(row, iSettle)) || isoDate;
      const txType = cell(row, iType) || "Cash";

      const { category, isSweep } = classifyActionClient(actRaw, symRaw, amount);
      const isOption = Boolean(symRaw && OPTION_SYM_RE.test(symRaw));
      const baseSig = `${isoDate}|${acctId}|${actRaw.toUpperCase().slice(0, 80)}|${symRaw}|${qty.toFixed(6)}|${price.toFixed(4)}|${amount.toFixed(2)}`;
      const occ = sigOcc.get(baseSig) || 0;
      sigOcc.set(baseSig, occ + 1);
      const id = hashString(`${baseSig}|${occ}`);

      transactions.push({
        id,
        date: isoDate,
        settlementDate: settleIso,
        accountId: acctId,
        accountName: acctName,
        action: actRaw,
        category,
        isSweep,
        isOption,
        symbol: symRaw,
        description: descRaw,
        quantity: +qty.toFixed(6),
        price: +price.toFixed(4),
        commission: +Math.abs(comm).toFixed(2),
        fees: +Math.abs(fee).toFixed(2),
        accruedInterest: +accr.toFixed(2),
        amount: +amount.toFixed(2),
        cashBalance: Number.isFinite(cashBalParsed) ? +cashBalParsed.toFixed(2) : null,
        accountTypeFlag: txType,
      });
    }

    if (!transactions.length) throw new Error("No dated activity rows found in CSV.");
    transactions.sort((a, b) => (a.date < b.date ? -1 : a.date > b.date ? 1 : a.id.localeCompare(b.id)));
    return {
      kind: "activity_csv",
      filename,
      sha256: hashString(rawText),
      sizeBytes: rawText.length,
      accounts,
      transactions,
    };
  }

  function parseBalancesCsvClient(table, hdrIdx, filename, rawText) {
    const hdr = table[hdrIdx].map((c) => String(c || "").trim().toLowerCase());
    const iDate = findCsvCol(hdr, "date", "as of date", "month");
    const iAcctNum = findCsvCol(hdr, "account number", "account #");
    const iAcctName = findCsvCol(hdr, "account name", "account");
    const iBal = findCsvCol(hdr, "ending value", "ending balance", "account value", "balance", "total value", "net worth");
    const iCash = findCsvCol(hdr, "cash", "core", "cash balance");
    const cell = (row, idx) => (idx >= 0 && idx < row.length ? String(row[idx] || "").trim() : "");

    const accounts = {};
    const balanceHistory = [];
    for (let r = hdrIdx + 1; r < table.length; r++) {
      const row = table[r];
      if (!row || row.length < 2) continue;
      const isoDate = parseDateIso(cell(row, iDate));
      const bal = parseNumber(cell(row, iBal));
      if (!isoDate || !Number.isFinite(bal)) continue;
      const acctNum = cell(row, iAcctNum);
      const acctName = cell(row, iAcctName) || (acctNum ? `Fidelity ${acctNum}` : "Fidelity Portfolio");
      const acctId = normalizeAccountId(acctNum, acctName);
      const { type, taxBucket } = classifyAccountType(acctName, acctNum);
      if (!accounts[acctId]) {
        accounts[acctId] = {
          id: acctId,
          number: acctNum || acctId,
          maskedNumber: maskAccountNumber(acctNum || acctId),
          name: acctName,
          type,
          taxBucket,
          institution: "Fidelity",
        };
      }
      const cashV = parseNumber(cell(row, iCash));
      balanceHistory.push({
        date: isoDate,
        accountId: acctId,
        balance: +bal.toFixed(2),
        cash: Number.isFinite(cashV) ? +cashV.toFixed(2) : null,
        source: "balances_csv",
      });
    }
    if (!balanceHistory.length) throw new Error("No balance rows found in CSV.");
    return {
      kind: "balances_csv",
      filename,
      sha256: hashString(rawText),
      sizeBytes: rawText.length,
      accounts,
      balanceHistory,
    };
  }

  const EMPOWER_PARSER_VERSION = 2;

  function inferInstitutionClient(accountName, fallback = "Empower") {
    const low = String(accountName || "").toLowerCase();
    if (/\bboa\b/.test(low) || low.includes("bank of america") || low.includes("customized cash rewards") || low.includes("adv plus banking") || low.includes("advantage savings")) {
      return "Bank of America";
    }
    if (low.includes("vftc") || low.includes("vanguard")) return "Vanguard";
    if (low.includes("citibank") || /\bciti\b/.test(low)) return "Citi";
    if (low.includes("healthequity")) return "HealthEquity";
    if (/\bpnc\b/.test(low)) return "PNC";
    const firms = [
      "Fidelity", "Charles Schwab", "Schwab", "Chase",
      "Wells Fargo", "Amex", "American Express", "Capital One", "Discover",
      "Robinhood", "Coinbase", "E*TRADE", "Morgan Stanley", "Interactive Brokers",
      "Marcus", "Ally", "SoFi", "Wealthfront", "Betterment", "Empower", "PayPal",
    ];
    for (const f of firms) {
      if (low.includes(f.toLowerCase())) {
        if (f === "Schwab") return "Charles Schwab";
        if (f === "Amex") return "American Express";
        return f;
      }
    }
    return fallback;
  }

  const EMP_CORE_SWEEP_RE = /REDEMPTION\s+FROM\s+CORE|PURCHASE\s+INTO\s+CORE|BANK\s+DEPOSIT\s+SWEEP|FIDELITY\s+GOVERNMENT\s+MONEY\s+MARKET|FIDELITY\s+GOVERNMENT\s+CASH\s+RESERVES|FDIC\s+INSURED\s+DEPOSIT|CORE\s+ACCOUNT/i;
  const EMP_EXCHANGE_RE = /\bEXCHANGE\s*(?:IN|OUT)\b|EXCHANGEIN|EXCHANGEOUT|REALIZEDGAINLOSS/i;
  const EMP_INT_XFER_RE = /^(?:AUTOMATIC\s+TRANSFER|ONLINE\s+BANKING\s+TRANSFER|ONLINE\s+SCHEDULED\s+PAYMENT|TRANSFER\s+(?:TO|FROM)\b|JOURNALED\b)/i;

  function classifyEmpowerTxClient(catRaw, descRaw, amount) {
    const cat = String(catRaw || "").toUpperCase().trim();
    const desc = String(descRaw || "").toUpperCase().trim();
    let symHint = "";
    const mSym = /\(([A-Z]{1,5}(?:\.[A-Z])?)\)/.exec(desc);
    if (mSym && !["CASH", "MARG", "ACH", "EFT", "IRA", "HSA", "USD", "CD", "INC", "ETF"].includes(mSym[1])) {
      symHint = mSym[1];
    }

    const isIncomeDesc = /(DIVIDEND|INTEREST EARNED|INTEREST PAID|INTEREST PAYMENT|TAXABLE INTEREST|INTEREST CREDIT)/.test(desc);
    if (cat.includes("CAP GAIN") || cat.includes("CAPITAL GAIN")) return { category: "cap_gain", symHint, isSweep: false };
    if (cat.includes("DIVIDEND") || (cat.includes("INVESTMENT INCOME") && desc.includes("DIV"))) return { category: amount >= 0 ? "dividend" : "fee", symHint, isSweep: false };
    if (cat.includes("INTEREST") || (cat.includes("INVESTMENT INCOME") && (desc.includes("INTEREST") || desc.includes("FDIC")))) return { category: amount >= 0 ? "interest" : "fee", symHint, isSweep: false };
    if (cat.includes("INVESTMENT INCOME")) return { category: amount >= 0 ? "dividend" : "fee", symHint, isSweep: false };

    if (EMP_CORE_SWEEP_RE.test(desc) && !isIncomeDesc) {
      return { category: amount > 0 ? "sweep_sell" : "sweep_buy", symHint, isSweep: true };
    }
    if (EMP_EXCHANGE_RE.test(desc)) {
      return { category: amount >= 0 ? "transfer_in" : "transfer_out", symHint, isSweep: false };
    }
    if (desc.includes("YOU BOUGHT") || cat.includes("SECURITIES TRADES") || cat === "BUY" || cat === "SELL") {
      if (amount < 0 || desc.includes("YOU BOUGHT") || desc.includes("BOUGHT ") || desc.startsWith("BUY ")) return { category: "trade_buy", symHint, isSweep: false };
      if (amount > 0 || desc.includes("YOU SOLD") || desc.includes("SOLD ") || desc.startsWith("SELL ")) return { category: "trade_sell", symHint, isSweep: false };
      return { category: "other", symHint, isSweep: false };
    }
    if (desc.includes("YOU SOLD")) return { category: "trade_sell", symHint, isSweep: false };

    if (/TRANSFER|CREDIT CARD PAYMENT|INTERNAL/.test(cat) || cat === "SAVINGS" || EMP_INT_XFER_RE.test(desc)) {
      return { category: amount >= 0 ? "transfer_in" : "transfer_out", symHint: "", isSweep: false };
    }
    if (/TAX|\bIRS\b/.test(cat)) return { category: "tax", symHint: "", isSweep: false };
    if (/FEE|SERVICE CHARGE|ADVISORY|BANK FEE/.test(cat)) return { category: amount <= 0 ? "fee" : "contribution", symHint: "", isSweep: false };
    if (/PAYCHECK|SALARY|INCOME|DEPOSIT|RETIREMENT CONTRIB|CONTRIBUTION|BONUS|CONSULTING|REFUND|REIMBURSE|REWARD/.test(cat)) {
      return { category: amount >= 0 ? "contribution" : "withdrawal", symHint: "", isSweep: false };
    }
    if (amount > 0) {
      if (/DIVIDEND|DIV /.test(desc)) return { category: "dividend", symHint, isSweep: false };
      if (desc.includes("INTEREST")) return { category: "interest", symHint, isSweep: false };
      if (desc.includes("TRANSFER")) return { category: "transfer_in", symHint: "", isSweep: false };
      return { category: "contribution", symHint, isSweep: false };
    }
    if (amount < 0) {
      if (desc.includes("TRANSFER")) return { category: "transfer_out", symHint: "", isSweep: false };
      return { category: "withdrawal", symHint, isSweep: false };
    }
    return { category: "other", symHint, isSweep: false };
  }

  function formatEmpowerActionClient(catRaw, descRaw, tagsRaw) {
    let d = String(descRaw || "")
      .replace(/\s+Ex-div\s+Date\b.*$/i, "")
      .replace(/\s+Not\s+Cover(?:e)?d\s+By\s+Sipc\b/i, "")
      .replace(/\s{2,}/g, " ")
      .trim();
    let label = d || catRaw || "Empower Transaction";
    if (tagsRaw) label = `${label} [${tagsRaw}]`;
    return label;
  }

  function parseEmpowerTransactionsCsvClient(table, hdrIdx, filename, rawText) {
    const hdr = table[hdrIdx].map((c) => String(c || "").trim().toLowerCase());
    const iDate = findCsvCol(hdr, "date");
    const iAcct = findCsvCol(hdr, "account", "account name");
    const iAcctNum = findCsvCol(hdr, "account number", "account #");
    const iDesc = findCsvCol(hdr, "description", "original description", "merchant");
    const iOrigDesc = findCsvCol(hdr, "original description");
    const iCat = findCsvCol(hdr, "category");
    const iTags = findCsvCol(hdr, "tags", "tag");
    const iNotes = findCsvCol(hdr, "notes", "note", "memo");
    const iAmt = findCsvCol(hdr, "amount", "amount ($)");
    const cell = (row, idx) => (idx >= 0 && idx < row.length ? String(row[idx] || "").trim() : "");

    const accounts = {};
    const transactions = [];
    const sigOcc = new Map();

    for (let r = hdrIdx + 1; r < table.length; r++) {
      const row = table[r];
      if (!row || row.length < 3) continue;
      const isoDate = parseDateIso(cell(row, iDate));
      const amt = parseNumber(cell(row, iAmt));
      if (!isoDate || !Number.isFinite(amt)) continue;

      const rawAcctName = cell(row, iAcct) || "Empower Account";
      const acctName = cleanEmpowerAccountName(rawAcctName);
      const { acctNum, last4 } = extractAccountHint(rawAcctName, cell(row, iAcctNum));
      const acctId = normalizeAccountId(acctNum, rawAcctName, last4);
      const { type, taxBucket } = classifyAccountType(acctName, acctNum);
      const instName = inferInstitutionClient(acctName, "Empower");
      const masked = acctNum ? maskAccountNumber(acctNum) : (last4 ? `•••${last4}` : instName);
      if (!accounts[acctId]) {
        accounts[acctId] = {
          id: acctId,
          number: acctNum || last4 || acctId,
          last4,
          maskedNumber: masked,
          name: acctName,
          type,
          taxBucket,
          institution: instName,
        };
      }

      const descRaw = cell(row, iDesc) || cell(row, iOrigDesc);
      const catRaw = cell(row, iCat);
      const tagsRaw = cell(row, iTags);
      const notesRaw = cell(row, iNotes);
      const { category, symHint, isSweep } = classifyEmpowerTxClient(catRaw, descRaw, amt);
      const actionLabel = formatEmpowerActionClient(catRaw, descRaw, tagsRaw);

      const baseSig = `EMP2|${isoDate}|${acctId}|${catRaw.toUpperCase().slice(0, 40)}|${descRaw.toUpperCase().slice(0, 80)}|${amt.toFixed(2)}`;
      const occ = sigOcc.get(baseSig) || 0;
      sigOcc.set(baseSig, occ + 1);
      const id = "emp_" + hashString(`${baseSig}|${occ}`).slice(0, 14);

      transactions.push({
        id,
        date: isoDate,
        settlementDate: isoDate,
        accountId: acctId,
        accountName: acctName,
        action: actionLabel,
        category,
        empowerCategory: catRaw,
        tags: tagsRaw,
        notes: notesRaw,
        isSweep,
        isOption: false,
        symbol: symHint,
        description: descRaw,
        quantity: 0,
        price: 0,
        commission: 0,
        fees: category === "fee" ? +Math.abs(amt).toFixed(2) : 0,
        accruedInterest: 0,
        amount: +amt.toFixed(2),
        cashBalance: null,
        accountTypeFlag: "Empower",
      });
    }

    if (!transactions.length) throw new Error("No dated transactions found in Empower CSV.");
    transactions.sort((a, b) => (a.date < b.date ? -1 : a.date > b.date ? 1 : a.id.localeCompare(b.id)));
    return {
      kind: "empower_transactions_csv",
      parserVersion: EMPOWER_PARSER_VERSION,
      filename,
      sha256: hashString(rawText),
      sizeBytes: rawText.length,
      accounts,
      transactions,
    };
  }

  const EMP_SUMMARY_COLS = new Set([
    "net worth", "networth", "total", "total net worth", "assets",
    "total assets", "liabilities", "total liabilities", "change", "delta",
  ]);

  function parseEmpowerWideBalancesCsvClient(table, hdrIdx, filename, rawText) {
    const rawHdrs = table[hdrIdx].map((c) => String(c || "").trim());
    const lowHdrs = rawHdrs.map((c) => c.toLowerCase());
    let nwColIdx = -1;
    const compCols = [];
    for (let i = 1; i < lowHdrs.length; i++) {
      const h = lowHdrs[i];
      if (!h) continue;
      if (["net worth", "networth", "total net worth"].includes(h)) nwColIdx = i;
      if (!EMP_SUMMARY_COLS.has(h)) compCols.push(i);
    }
    if (!compCols.length) {
      if (nwColIdx >= 1) compCols.push(nwColIdx);
      else for (let i = 1; i < lowHdrs.length; i++) if (lowHdrs[i]) compCols.push(i);
    }

    const datedRows = [];
    for (let r = hdrIdx + 1; r < table.length; r++) {
      const row = table[r];
      if (!row || row.length < 2) continue;
      const isoDate = parseDateIso(row[0]);
      if (!isoDate) continue;
      const vals = {};
      let hasVal = false;
      for (const ci of compCols) {
        if (ci < row.length) {
          const v = parseNumber(row[ci]);
          if (Number.isFinite(v)) { vals[ci] = v; hasVal = true; }
        }
      }
      if (!hasVal) continue;
      const nwVal = (nwColIdx >= 1 && nwColIdx < row.length) ? parseNumber(row[nwColIdx]) : NaN;
      datedRows.push({ isoDate, vals, nwVal });
    }
    if (!datedRows.length) throw new Error("No dated balance rows found in wide Net Worth CSV.");

    const colMeta = {};
    const liabCols = new Set();
    for (const ci of compCols) {
      const colName = rawHdrs[ci];
      const { type, taxBucket } = classifyAccountType(colName);
      const acctId = normalizeAccountId("", colName);
      colMeta[ci] = { acctId, colName, type, taxBucket };
      if (taxBucket === "liability") liabCols.add(ci);
    }

    let negateLiabilities = false;
    if (liabCols.size) {
      const samples = [];
      for (const dr of datedRows) {
        for (const ci of liabCols) {
          if (dr.vals[ci] !== undefined && Math.abs(dr.vals[ci]) > 0.01) samples.push(dr.vals[ci]);
        }
      }
      if (samples.length && samples.filter((v) => v > 0).length > samples.length * 0.7) {
        if (nwColIdx >= 1) {
          let errAdd = 0, errSub = 0, nChk = 0;
          for (const dr of datedRows) {
            if (!Number.isFinite(dr.nwVal)) continue;
            let sAdd = 0, sSub = 0;
            for (const [ciStr, v] of Object.entries(dr.vals)) {
              const ci = Number(ciStr);
              sAdd += v;
              sSub += liabCols.has(ci) ? -Math.abs(v) : v;
            }
            errAdd += Math.abs(sAdd - dr.nwVal);
            errSub += Math.abs(sSub - dr.nwVal);
            nChk++;
          }
          negateLiabilities = nChk === 0 || errSub < errAdd;
        } else {
          negateLiabilities = true;
        }
      }
    }

    const accounts = {};
    const latestByAcct = {};
    const balanceHistory = [];
    for (const dr of datedRows) {
      for (const [ciStr, v] of Object.entries(dr.vals)) {
        const ci = Number(ciStr);
        const m = colMeta[ci];
        const signedV = +((negateLiabilities && liabCols.has(ci)) ? -Math.abs(v) : v).toFixed(2);
        if (!accounts[m.acctId]) {
          accounts[m.acctId] = {
            id: m.acctId,
            number: m.acctId,
            maskedNumber: "Empower",
            name: m.colName,
            type: m.type,
            taxBucket: m.taxBucket,
            institution: inferInstitutionClient(m.colName, "Empower"),
          };
        }
        if (!latestByAcct[m.acctId] || dr.isoDate >= latestByAcct[m.acctId].date) {
          latestByAcct[m.acctId] = { date: dr.isoDate, bal: signedV };
        }
        balanceHistory.push({ date: dr.isoDate, accountId: m.acctId, balance: signedV, source: "empower_csv" });
      }
    }
    for (const [aid, info] of Object.entries(latestByAcct)) {
      accounts[aid].currentValue = info.bal;
      accounts[aid].asOf = info.date;
      if (accounts[aid].taxBucket === "cash") { accounts[aid].cashValue = info.bal; accounts[aid].investedValue = 0; }
      else if (accounts[aid].taxBucket !== "liability") { accounts[aid].investedValue = info.bal; accounts[aid].cashValue = 0; }
    }

    return {
      kind: "empower_balances_wide_csv",
      filename,
      sha256: hashString(rawText),
      sizeBytes: rawText.length,
      accounts,
      balanceHistory,
    };
  }

  function normAcctNameClient(name) {
    return String(name || "").toLowerCase().replace(/[^a-z0-9]+/g, " ").trim();
  }

  function isEmpowerTxClient(tx) {
    return Boolean(tx && (tx.accountTypeFlag === "Empower" || String(tx.id || "").startsWith("emp_")));
  }

  function propagateAcctNameClient(vault, aid, newName) {
    for (const col of ["positions", "transactions", "orders"]) {
      for (const item of vault[col] || []) {
        if (item.accountId === aid) item.accountName = newName;
      }
    }
  }

  function matchEmpowerAccountsClient(vault, empAccounts, empTxs) {
    const existing = vault.accounts || {};
    const nonEmpByAid = new Map();
    for (const tx of vault.transactions || []) {
      if (!isEmpowerTxClient(tx) && tx.accountId) {
        if (!nonEmpByAid.has(tx.accountId)) nonEmpByAid.set(tx.accountId, []);
        nonEmpByAid.get(tx.accountId).push(tx);
      }
    }
    const candidates = {};
    for (const [aid, a] of Object.entries(existing)) {
      if (a.snapTradeId || a.currentValue || nonEmpByAid.has(aid)) candidates[aid] = a;
    }
    if (!Object.keys(candidates).length) return {};

    const candLast4 = {};
    const byLast4 = new Map();
    const byNormName = new Map();
    for (const [aid, a] of Object.entries(candidates)) {
      const l4 = extractLast4FromAcct(a);
      candLast4[aid] = l4;
      if (l4) {
        if (!byLast4.has(l4)) byLast4.set(l4, []);
        byLast4.get(l4).push(aid);
      }
      const nn = normAcctNameClient(a.name);
      if (nn) {
        if (!byNormName.has(nn)) byNormName.set(nn, []);
        byNormName.get(nn).push(aid);
      }
    }

    const mapping = {};
    const claimed = new Set();

    // Tier 1: Last-4 match
    for (const [eAid, ea] of Object.entries(empAccounts || {})) {
      const l4 = extractLast4FromAcct(ea);
      if (!l4) continue;
      const hits = (byLast4.get(l4) || []).filter((cid) => !claimed.has(cid));
      if (hits.length === 1) {
        mapping[eAid] = hits[0];
        claimed.add(hits[0]);
      } else if (hits.length > 1) {
        const eInst = String(ea.institution || "").toLowerCase();
        const sameInst = hits.filter((cid) => String(candidates[cid].institution || "").toLowerCase() === eInst);
        if (sameInst.length === 1) { mapping[eAid] = sameInst[0]; claimed.add(sameInst[0]); }
        else {
          const sameBk = hits.filter((cid) => candidates[cid].taxBucket === ea.taxBucket);
          if (sameBk.length === 1) { mapping[eAid] = sameBk[0]; claimed.add(sameBk[0]); }
        }
      }
    }

    // Tier 2: Exact normalized name match
    for (const [eAid, ea] of Object.entries(empAccounts || {})) {
      if (mapping[eAid]) continue;
      const nn = normAcctNameClient(ea.name);
      if (!nn) continue;
      const eL4 = extractLast4FromAcct(ea);
      const hits = (byNormName.get(nn) || []).filter((cid) => !claimed.has(cid) && (!eL4 || !candLast4[cid] || candLast4[cid] === eL4));
      if (hits.length === 1) {
        mapping[eAid] = hits[0];
        claimed.add(hits[0]);
      }
    }

    // Tier 3: High-confidence (date, amount) transaction fingerprint match
    const unmatched = Object.keys(empAccounts || {}).filter((eAid) => !mapping[eAid]);
    if (unmatched.length) {
      const unmatchedSet = new Set(unmatched);
      const stFp = new Map();
      const stMinDate = new Map();
      for (const [cid, txs] of nonEmpByAid.entries()) {
        if (claimed.has(cid) || txs.length < 5) continue;
        const cnt = new Map();
        let minD = "9999";
        for (const t of txs) {
          if (t.date < minD) minD = t.date;
          const k = `${t.date}|${Number(t.amount || 0).toFixed(2)}`;
          cnt.set(k, (cnt.get(k) || 0) + 1);
        }
        stFp.set(cid, { cnt, total: txs.length });
        stMinDate.set(cid, minD);
      }

      if (stFp.size) {
        const empByAid = new Map();
        for (const t of empTxs || []) {
          if (!unmatchedSet.has(t.accountId)) continue;
          if (!empByAid.has(t.accountId)) empByAid.set(t.accountId, []);
          empByAid.get(t.accountId).push(t);
        }
        const scored = [];
        for (const eAid of unmatched) {
          const etxs = empByAid.get(eAid);
          if (!etxs || etxs.length < 5) continue;
          const ea = empAccounts[eAid];
          const eL4 = extractLast4FromAcct(ea);
          for (const [cid, { cnt: sCnt, total: sTot }] of stFp.entries()) {
            if (eL4 && candLast4[cid] && eL4 !== candLast4[cid]) continue;
            const smin = stMinDate.get(cid);
            const eCnt = new Map();
            let eInLen = 0;
            for (const t of etxs) {
              if (t.date >= smin) {
                eInLen++;
                const k = `${t.date}|${Number(t.amount || 0).toFixed(2)}`;
                eCnt.set(k, (eCnt.get(k) || 0) + 1);
              }
            }
            if (eInLen < 5) continue;
            let inter = 0;
            for (const [k, c] of eCnt.entries()) {
              const sc = sCnt.get(k);
              if (sc) inter += Math.min(c, sc);
            }
            const denom = Math.min(eInLen, sTot);
            const ratio = denom ? inter / denom : 0;
            if (inter >= 5 && ratio >= 0.75) {
              const bkBonus = candidates[cid].taxBucket === ea.taxBucket ? 1 : 0;
              scored.push({ ratio, bkBonus, inter, eAid, cid });
            }
          }
        }
        scored.sort((a, b) => (b.ratio - a.ratio) || (b.bkBonus - a.bkBonus) || (b.inter - a.inter));
        for (const s of scored) {
          if (!mapping[s.eAid] && !claimed.has(s.cid)) {
            mapping[s.eAid] = s.cid;
            claimed.add(s.cid);
          }
        }
      }
    }
    return mapping;
  }

  const NATIVE_BANK_XFER_RE = /(?:ONLINE\s+TRANSFER|TRANSFER\s+(?:TO|FROM)\s+|INTERNAL\s+TRANSFER|INTEREST\s+XFR|AUTOPAY|PAYMENT\s*[-–]?\s*THANK\s+YOU|ONLINE\s+PAYMENT|MOBILE\s+PAYMENT|CARD\s+PAYMENT|CREDIT\s+CARD\s+PAY|DISCOVER\s+E-?P|CHASE\s+CREDIT|AMEX\s+EPAY|CITI\s+CARD.*PAY|BANK\s+OF\s+AMERICA.*CARD|JOURNAL\s+FR|AUTOMATIC\s+PAYMENT|ONLINE\s+BANKING\s+PAYMENT\s+TO\s+CRD)/i;

  function extractFilenameLast4Client(filename) {
    const stem = String(filename || "").replace(/\.[^.]+$/, "");
    const m = stem.match(/(?<!\d)(\d{4})(?!\d)/g) || [];
    for (let i = m.length - 1; i >= 0; i--) {
      const yr = Number(m[i]);
      if (!(yr >= 1990 && yr <= 2039)) return m[i];
    }
    return "";
  }

  function classifyNativeBankTxClient(desc, amount, isCard) {
    const up = String(desc || "").toUpperCase();
    if (NATIVE_BANK_XFER_RE.test(up)) return amount >= 0 ? "transfer_in" : "transfer_out";
    if (up.includes("INTEREST") && amount > 0) return "interest";
    if (up.includes("DIVIDEND") && amount > 0) return "dividend";
    if (/(ANNUAL FEE|MONTHLY MAINTENANCE FEE|OVERDRAFT FEE|WIRE FEE|FOREIGN TRANSACTION FEE)/.test(up)) return "fee";
    if (isCard) return amount > 0 ? "refund" : "spending";
    return amount >= 0 ? "contribution" : "withdrawal";
  }

  function parseBofaBankCsvClient(table, hdrIdx, filename, rawText) {
    const hdr = table[hdrIdx].map((c) => String(c || "").trim().toLowerCase());
    const iDate = findCsvCol(hdr, "date");
    const iDesc = findCsvCol(hdr, "description");
    const iAmt = findCsvCol(hdr, "amount");
    const iBal = findCsvCol(hdr, "running bal.", "running bal", "running balance");
    const last4 = extractFilenameLast4Client(filename);
    const isSav = String(filename || "").toLowerCase().includes("saving");
    const acctName = `Bank of America ${isSav ? "Savings" : "Checking"}${last4 ? " - " + last4 : ""}`;
    const acctId = normalizeAccountId(last4, acctName);
    const acctObj = {
      id: acctId, number: last4 || acctId, last4, maskedNumber: last4 ? `•••${last4}` : maskAccountNumber(acctId),
      name: acctName, type: "Cash & Banking", taxBucket: "cash", institution: "Bank of America",
      currentValue: 0, cashValue: 0, investedValue: 0, costBasis: 0, dayGain: 0, totalGain: 0, asOf: null,
    };
    const transactions = [];
    const balByDate = new Map();
    const occ = new Map();
    let latestDt = "", latestBal = null;
    for (let r = hdrIdx + 1; r < table.length; r++) {
      const row = table[r];
      const d = parseDateIso(cell(row, iDate));
      if (!d) continue;
      const desc = cell(row, iDesc);
      if (desc.toLowerCase().startsWith("beginning balance")) {
        const rb0 = parseNumber(cell(row, iBal));
        if (Number.isFinite(rb0)) balByDate.set(d, +rb0.toFixed(2));
        continue;
      }
      const amt = parseNumber(cell(row, iAmt));
      if (!Number.isFinite(amt)) continue;
      const rb = parseNumber(cell(row, iBal));
      if (Number.isFinite(rb)) {
        balByDate.set(d, +rb.toFixed(2));
        if (d >= latestDt) { latestDt = d; latestBal = +rb.toFixed(2); }
      }
      const cat = classifyNativeBankTxClient(desc, amt, false);
      const baseSig = `bofa_b|${acctId}|${d}|${amt.toFixed(2)}|${desc.slice(0, 48)}`;
      const c = (occ.get(baseSig) || 0) + 1; occ.set(baseSig, c);
      transactions.push({
        id: `bofa_${hashString(baseSig + "|" + c)}`,
        date: d, settlementDate: d, accountId: acctId, accountName: acctName,
        action: desc || (amt >= 0 ? "DEPOSIT" : "WITHDRAWAL"), category: cat, isSweep: false, isOption: false,
        symbol: "", description: desc, quantity: 0, price: 0, commission: 0, fees: 0, accruedInterest: 0,
        amount: +amt.toFixed(2), cashBalance: Number.isFinite(rb) ? +rb.toFixed(2) : null, accountTypeFlag: "BofA",
      });
    }
    if (latestBal !== null) { acctObj.currentValue = latestBal; acctObj.cashValue = latestBal; acctObj.asOf = latestDt; }
    const balanceHistory = Array.from(balByDate.entries()).sort((a, b) => a[0].localeCompare(b[0]))
      .map(([date, balance]) => ({ date, accountId: acctId, balance, source: "balances_csv" }));
    return {
      kind: "bofa_bank_csv", filename, sha256: hashString(rawText), sizeBytes: rawText.length,
      accounts: { [acctId]: acctObj }, transactions, balanceHistory, rowCount: transactions.length,
    };
  }

  function parseBofaCardCsvClient(table, hdrIdx, filename, rawText) {
    const hdr = table[hdrIdx].map((c) => String(c || "").trim().toLowerCase());
    const iDate = findCsvCol(hdr, "posted date");
    const iRef = findCsvCol(hdr, "reference number");
    const iPayee = findCsvCol(hdr, "payee");
    const iAddr = findCsvCol(hdr, "address");
    const iAmt = findCsvCol(hdr, "amount");
    const last4 = extractFilenameLast4Client(filename);
    const acctName = `Bank of America Credit Card${last4 ? " - " + last4 : ""}`;
    const acctId = normalizeAccountId(last4, acctName);
    const acctObj = {
      id: acctId, number: last4 || acctId, last4, maskedNumber: last4 ? `•••${last4}` : maskAccountNumber(acctId),
      name: acctName, type: "Credit Card", taxBucket: "liability", institution: "Bank of America",
      currentValue: 0, cashValue: 0, investedValue: 0, costBasis: 0, dayGain: 0, totalGain: 0, asOf: null,
    };
    const transactions = [];
    const occ = new Map();
    for (let r = hdrIdx + 1; r < table.length; r++) {
      const row = table[r];
      const d = parseDateIso(cell(row, iDate));
      if (!d) continue;
      const payee = cell(row, iPayee);
      const addr = cell(row, iAddr);
      const ref = cell(row, iRef);
      const amt = parseNumber(cell(row, iAmt));
      if (!Number.isFinite(amt)) continue;
      const desc = addr && !payee.includes(addr) ? `${payee} ${addr}`.trim() : payee;
      const cat = classifyNativeBankTxClient(desc, amt, true);
      const baseSig = `bofa_c|${acctId}|${d}|${amt.toFixed(2)}|${ref || payee.slice(0, 48)}`;
      const c = (occ.get(baseSig) || 0) + 1; occ.set(baseSig, c);
      transactions.push({
        id: `bofa_${hashString(baseSig + "|" + c)}`,
        date: d, settlementDate: d, accountId: acctId, accountName: acctName,
        action: payee || desc, category: cat, isSweep: false, isOption: false,
        symbol: "", description: desc, quantity: 0, price: 0, commission: 0, fees: 0, accruedInterest: 0,
        amount: +amt.toFixed(2), cashBalance: null, accountTypeFlag: "BofA",
      });
    }
    return {
      kind: "bofa_card_csv", filename, sha256: hashString(rawText), sizeBytes: rawText.length,
      accounts: { [acctId]: acctObj }, transactions, balanceHistory: [], rowCount: transactions.length,
    };
  }

  function parseCitiCsvClient(table, hdrIdx, filename, rawText) {
    const hdr = table[hdrIdx].map((c) => String(c || "").trim().toLowerCase());
    const iDate = findCsvCol(hdr, "date");
    const iDesc = findCsvCol(hdr, "description");
    const iDeb = findCsvCol(hdr, "debit");
    const iCred = findCsvCol(hdr, "credit");
    const iMem = findCsvCol(hdr, "member name");
    const fl = String(filename || "").toLowerCase();
    const isBank = /(checking|saving|deposit|bank)/.test(fl) && iMem < 0;
    const isCard = !isBank;
    const last4 = extractFilenameLast4Client(filename);
    const acctName = `${isBank ? "Citi Bank Account" : "Citi Credit Card"}${last4 ? " - " + last4 : ""}`;
    const acctId = normalizeAccountId(last4, acctName);
    const acctObj = {
      id: acctId, number: last4 || acctId, last4, maskedNumber: last4 ? `•••${last4}` : maskAccountNumber(acctId),
      name: acctName, type: isBank ? "Cash & Banking" : "Credit Card", taxBucket: isBank ? "cash" : "liability", institution: "Citi",
      currentValue: 0, cashValue: 0, investedValue: 0, costBasis: 0, dayGain: 0, totalGain: 0, asOf: null,
    };
    const transactions = [];
    const occ = new Map();
    for (let r = hdrIdx + 1; r < table.length; r++) {
      const row = table[r];
      const d = parseDateIso(cell(row, iDate));
      if (!d) continue;
      const desc = cell(row, iDesc);
      const deb = parseNumber(cell(row, iDeb));
      const cred = parseNumber(cell(row, iCred));
      if (!Number.isFinite(deb) && !Number.isFinite(cred)) continue;
      const amt = (Number.isFinite(cred) ? Math.abs(cred) : 0) - (Number.isFinite(deb) ? Math.abs(deb) : 0);
      if (Math.abs(amt) < 1e-6) continue;
      const cat = classifyNativeBankTxClient(desc, amt, isCard);
      const baseSig = `citi|${acctId}|${d}|${amt.toFixed(2)}|${desc.slice(0, 48)}`;
      const c = (occ.get(baseSig) || 0) + 1; occ.set(baseSig, c);
      transactions.push({
        id: `citi_${hashString(baseSig + "|" + c)}`,
        date: d, settlementDate: d, accountId: acctId, accountName: acctName,
        action: desc, category: cat, isSweep: false, isOption: false,
        symbol: "", description: desc, quantity: 0, price: 0, commission: 0, fees: 0, accruedInterest: 0,
        amount: +amt.toFixed(2), cashBalance: null, accountTypeFlag: "Citi",
      });
    }
    return {
      kind: "citi_csv", filename, sha256: hashString(rawText), sizeBytes: rawText.length,
      accounts: { [acctId]: acctObj }, transactions, balanceHistory: [], rowCount: transactions.length,
    };
  }

  function mergeParsedIntoVaultClient(vault, parsed) {
    let clearedDemo = false;
    if (vault.isDemo) {
      const savedSettings = Object.assign({}, vault.settings);
      Object.assign(vault, createEmptyVault());
      vault.settings = savedSettings;
      clearedDemo = true;
    }

    let added = 0;
    let skippedDup = 0;
    let crossSourceDedup = 0;
    let accountsLinked = 0;
    const touched = [];

    if (parsed.kind === "empower_transactions_csv") {
      // Self-healing cleanup of legacy v1 Empower imports
      const hasLegacy = (vault.imports || []).some((imp) => imp.kind === "empower_transactions_csv" && Number(imp.parserVersion || 1) < EMPOWER_PARSER_VERSION);
      if (hasLegacy) {
        vault.transactions = (vault.transactions || []).filter((t) => !isEmpowerTxClient(t));
        const used = new Set();
        for (const p of vault.positions || []) used.add(p.accountId);
        for (const pt of vault.balanceHistory || []) used.add(pt.accountId);
        for (const t of vault.transactions || []) used.add(t.accountId);
        for (const aid of Object.keys(vault.accounts || {})) {
          const a = vault.accounts[aid];
          if (!a.snapTradeId && !used.has(aid) && !a.currentValue) delete vault.accounts[aid];
        }
        vault.imports = (vault.imports || []).filter((imp) => !(imp.kind === "empower_transactions_csv" && Number(imp.parserVersion || 1) < EMPOWER_PARSER_VERSION));
      }
    }

    const isBankCsv = parsed.kind === "bofa_bank_csv" || parsed.kind === "bofa_card_csv" || parsed.kind === "citi_csv";
    let empAcctMap = {};
    if (parsed.kind === "empower_transactions_csv" || isBankCsv) {
      empAcctMap = matchEmpowerAccountsClient(vault, parsed.accounts || {}, parsed.transactions || []);
    } else if (parsed.kind === "positions_csv" || parsed.kind === "activity_csv" || parsed.kind === "balances_csv") {
      const unseen = {};
      for (const [aid, acct] of Object.entries(parsed.accounts || {})) {
        if (!vault.accounts || !vault.accounts[aid]) unseen[aid] = acct;
      }
      if (Object.keys(unseen).length) {
        empAcctMap = matchEmpowerAccountsClient(vault, unseen, parsed.transactions || []);
      }
    }
    if (isBankCsv) {
      for (const [origAid, acct] of Object.entries(parsed.accounts || {})) {
        if (empAcctMap[origAid]) continue;
        const wantInst = String(acct.institution || "").toLowerCase();
        const wantBk = acct.taxBucket;
        const cands = Object.entries(vault.accounts || {})
          .filter(([, ea]) => String(ea.institution || "").toLowerCase() === wantInst && ea.taxBucket === wantBk)
          .map(([id]) => id);
        if (cands.length === 1) empAcctMap[origAid] = cands[0];
      }
    }
    accountsLinked = Object.keys(empAcctMap).length;
    const linkedTargets = new Set(Object.values(empAcctMap));

    for (const [origAid, acct] of Object.entries(parsed.accounts || {})) {
      const aid = empAcctMap[origAid] || origAid;
      touched.push(aid);
      const cur = vault.accounts[aid];
      if (!cur) {
        vault.accounts[aid] = Object.assign({}, acct);
      } else {
        const newName = String(acct.name || "").trim();
        const curName = String(cur.name || "").trim();
        if (newName && !isMaskedAcctName(newName)) {
          if (!curName || isMaskedAcctName(curName) || curName.startsWith("Fidelity ")) {
            cur.name = newName;
            propagateAcctNameClient(vault, aid, newName);
          }
        }
        for (const k of ["number", "last4", "maskedNumber", "type", "taxBucket", "institution"]) {
          if (acct[k] && !cur[k]) cur[k] = acct[k];
        }
        if (parsed.kind === "empower_transactions_csv" && linkedTargets.has(aid) && acct.taxBucket && acct.taxBucket !== "other") {
          if (cur.taxBucket === "other" || (acct.taxBucket === "liability" && cur.taxBucket !== "liability")) {
            cur.type = acct.type;
            cur.taxBucket = acct.taxBucket;
          }
        }
        if (parsed.kind === "positions_csv" && (acct.asOf || "") >= (cur.asOf || "")) {
          for (const k of ["currentValue", "cashValue", "investedValue", "costBasis", "dayGain", "dayGainSource", "dayPrevDate", "totalGain", "asOf", "positionsSource", "positionsUpdatedAt"]) {
            if (acct[k] !== undefined) cur[k] = acct[k];
          }
          cur.positionsSource = "positions_csv";
          cur.csvOverrideDate = String(acct.asOf || parsed.asOf || todayIso()).slice(0, 10);
          cur.csvOverrideAt = acct.positionsUpdatedAt || new Date().toISOString().replace(/\.\d+Z$/, "Z");
          delete cur.clearedAt;
        } else if (cur.clearedAt) {
          delete cur.clearedAt;
        }
      }
    }

    if (parsed.kind === "positions_csv") {
      const snapDate = parsed.asOf || todayIso();
      const touchedSet = new Set(Object.keys(parsed.accounts || {}).map((origAid) => empAcctMap[origAid] || origAid));
      const latestByAcct = {};
      for (const p of vault.positions || []) {
        latestByAcct[p.accountId] = (latestByAcct[p.accountId] || "") > (p.asOf || "") ? latestByAcct[p.accountId] : (p.asOf || "");
      }
      const kept = (vault.positions || []).filter((p) => !touchedSet.has(p.accountId) || (p.asOf || "") > snapDate);
      for (const rawP of parsed.positions || []) {
        const mappedAid = empAcctMap[rawP.accountId] || rawP.accountId;
        if (snapDate >= (latestByAcct[mappedAid] || "")) {
          const pCopy = Object.assign({}, rawP, {
            accountId: mappedAid,
            accountName: (vault.accounts[mappedAid] && vault.accounts[mappedAid].name) || rawP.accountName,
          });
          kept.push(pCopy);
          added++;
        } else {
          skippedDup++;
        }
      }
      vault.positions = kept;
    }

    if (parsed.kind === "activity_csv" || parsed.kind === "empower_transactions_csv" || isBankCsv) {
      const seen = new Set((vault.transactions || []).map((t) => t.id));
      if (parsed.kind === "empower_transactions_csv" || isBankCsv) {
        const nonEmpQ = new Map();
        for (const et of vault.transactions || []) {
          if (!isEmpowerTxClient(et)) {
            const k = `${et.accountId}|${et.date}|${Number(et.amount || 0).toFixed(2)}`;
            if (!nonEmpQ.has(k)) nonEmpQ.set(k, []);
            nonEmpQ.get(k).push(et);
          }
        }
        for (const rawT of parsed.transactions || []) {
          const targetAid = empAcctMap[rawT.accountId] || rawT.accountId;
          if (seen.has(rawT.id)) { skippedDup++; continue; }
          const k = `${targetAid}|${rawT.date}|${Number(rawT.amount || 0).toFixed(2)}`;
          const q = nonEmpQ.get(k);
          if (q && q.length) {
            const matched = q.pop();
            if (rawT.empowerCategory && !matched.empowerCategory) matched.empowerCategory = rawT.empowerCategory;
            if (rawT.tags && !matched.tags) matched.tags = rawT.tags;
            skippedDup++;
            crossSourceDedup++;
            continue;
          }
          const tCopy = Object.assign({}, rawT, {
            accountId: targetAid,
            accountName: (vault.accounts[targetAid] && vault.accounts[targetAid].name) || rawT.accountName,
          });
          seen.add(rawT.id);
          vault.transactions.push(tCopy);
          added++;
        }
      } else {
        for (const t of parsed.transactions || []) {
          if (seen.has(t.id)) { skippedDup++; continue; }
          seen.add(t.id);
          vault.transactions.push(t);
          added++;
        }
      }
      vault.transactions.sort((a, b) => (a.date < b.date ? -1 : a.date > b.date ? 1 : a.id.localeCompare(b.id)));
    }

    if (parsed.balanceHistory && parsed.balanceHistory.length) {
      const pri = { manual: 4, statement_pdf: 3, positions_csv: 2, snaptrade_api: 2, balances_csv: 2, empower_csv: 2 };
      const isBalImport = parsed.kind === "balances_csv" || parsed.kind === "empower_balances_wide_csv";
      const byKey = new Map();
      for (const pt of vault.balanceHistory || []) byKey.set(`${pt.date}|${pt.accountId}`, pt);
      for (const rawPt of parsed.balanceHistory) {
        const pt = empAcctMap[rawPt.accountId] ? Object.assign({}, rawPt, { accountId: empAcctMap[rawPt.accountId] }) : rawPt;
        const k = `${pt.date}|${pt.accountId}`;
        const prev = byKey.get(k);
        if (!prev) {
          byKey.set(k, pt);
          if (isBalImport) added++;
        } else if ((pri[pt.source] || 1) >= (pri[prev.source] || 1)) {
          byKey.set(k, pt);
        } else if (isBalImport) {
          skippedDup++;
        }
      }
      vault.balanceHistory = Array.from(byKey.values()).sort((a, b) => (a.date < b.date ? -1 : a.date > b.date ? 1 : a.accountId.localeCompare(b.accountId)));

      // Recompute account-level dayGain against prior-day balanceHistory for positions_csv
      // so realized intraday P&L from closed/rotated trades is captured in Today's Change.
      if (parsed.kind === "positions_csv") {
        const bhByAid = new Map();
        for (const pt of vault.balanceHistory) {
          if (!bhByAid.has(pt.accountId)) bhByAid.set(pt.accountId, []);
          bhByAid.get(pt.accountId).push(pt);
        }
        for (const origAid of Object.keys(parsed.accounts || {})) {
          const aid = empAcctMap[origAid] || origAid;
          const acctObj = vault.accounts[aid];
          const curDate = acctObj && acctObj.asOf;
          const pts = bhByAid.get(aid) || [];
          if (!acctObj || !curDate || !pts.length) continue;
          const curMs = Date.parse(`${curDate}T00:00:00Z`);
          if (!Number.isFinite(curMs)) continue;
          for (let j = pts.length - 1; j >= 0; j--) {
            const prevPt = pts[j];
            if (prevPt.date >= curDate || prevPt.balance == null) continue;
            const gap = Math.round((curMs - Date.parse(`${prevPt.date}T00:00:00Z`)) / 86400000);
            if (gap >= 1 && gap <= 7) {
              acctObj.dayGain = +((Number(acctObj.currentValue || 0)) - Number(prevPt.balance)).toFixed(2);
              acctObj.dayPrevDate = prevPt.date;
              acctObj.dayGainSource = "balance_history";
            }
            break;
          }
        }
      }
    }

    const nowIso = new Date().toISOString().replace(/\.\d+Z$/, "Z");
    const rec = {
      id: (parsed.sha256 || hashString(parsed.filename + nowIso)).slice(0, 12),
      sha256: parsed.sha256 || "",
      filename: parsed.filename || "upload.csv",
      kind: parsed.kind,
      parserVersion: parsed.parserVersion || 1,
      sizeBytes: parsed.sizeBytes || 0,
      rowsAdded: added,
      rowsSkippedDup: skippedDup,
      accountsLinked,
      crossSourceDedup,
      accounts: Array.from(new Set(touched)).sort(),
      importedAt: nowIso,
    };
    vault.imports = [rec, ...(vault.imports || []).filter((r) => !rec.sha256 || r.sha256 !== rec.sha256)].slice(0, 100);
    vault.isDemo = false;
    vault.updatedAt = nowIso;

    return {
      kind: parsed.kind,
      filename: parsed.filename,
      added,
      skippedDup,
      accountsLinked,
      crossSourceDedup,
      accountsTouched: rec.accounts,
      clearedDemo,
    };
  }
