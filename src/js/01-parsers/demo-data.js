  // --- Built-in Deterministic Realistic Multi-Institution Sample Portfolio ---
  function generateDemoFidelityVault() {
    let seed = 20261221;
    const rand = () => {
      seed = (Math.imul(seed, 1664525) + 1013904223) >>> 0;
      return seed / 4294967296;
    };

    const vault = createEmptyVault();
    vault.isDemo = true;

    const acctsSpec = [
      { id: "Z18429104", number: "Z18429104", name: "Individual - TOD",       type: "Individual Brokerage", taxBucket: "taxable",      institution: "Fidelity",        startBal: 148000, monthlyAdd: 2600, growthBase: 0.0145 },
      { id: "234918201", number: "234918201", name: "Roth IRA",               type: "Roth IRA",             taxBucket: "tax_free",     institution: "Charles Schwab",  startBal: 82000,  monthlyAdd: 583,  growthBase: 0.0138 },
      { id: "234918209", number: "234918209", name: "Rollover IRA",           type: "Rollover IRA",         taxBucket: "tax_deferred", institution: "Fidelity",        startBal: 112000, monthlyAdd: 0,    growthBase: 0.0112 },
      { id: "884102931", number: "884102931", name: "Employer 401(k)",        type: "401(k)",               taxBucket: "tax_deferred", institution: "Fidelity",        startBal: 196000, monthlyAdd: 2450, growthBase: 0.0124 },
      { id: "241098312", number: "241098312", name: "Health Savings Account", type: "HSA",                  taxBucket: "hsa",          institution: "Bank of America", startBal: 26500,  monthlyAdd: 358,  growthBase: 0.0118 },
      { id: "Z99201442", number: "Z99201442", name: "Cash Management",        type: "Cash Management",      taxBucket: "cash",         institution: "Citi",            startBal: 34000,  monthlyAdd: 900,  growthBase: 0.0038 },
    ];

    // 24 months ending 2026-12
    const months = [];
    for (let i = 23; i >= 0; i--) {
      const d = new Date(Date.UTC(2026, 11 - i, 1));
      const y = d.getUTCFullYear();
      const m = d.getUTCMonth() + 1;
      const lastDay = new Date(Date.UTC(y, m, 0)).getUTCDate();
      months.push({
        ym: `${y}-${pad2(m)}`,
        startIso: `${y}-${pad2(m)}-01`,
        endIso: `${y}-${pad2(m)}-${pad2(lastDay)}`,
        midIso: `${y}-${pad2(m)}-15`,
        m,
        y,
      });
    }

    // Macro regime curve for realistic drawdowns and rallies
    const macroRets = [
      0.018, 0.026, 0.019, -0.036, 0.039, 0.024, 0.012, -0.021, 0.028, -0.009, 0.041, 0.016,
      0.022, -0.028, -0.044, 0.032, 0.048, 0.027, 0.015, -0.014, 0.029, 0.018, 0.031, 0.019,
    ];

    const runningBal = {};
    for (const a of acctsSpec) runningBal[a.id] = a.startBal;

    let txSeq = 1;
    const addTx = (tx) => {
      vault.transactions.push(Object.assign({
        id: `demo_tx_${String(txSeq++).padStart(4, "0")}`,
        settlementDate: tx.date,
        commission: 0,
        fees: 0,
        accruedInterest: 0,
        cashBalance: null,
        accountTypeFlag: "Cash",
        isSweep: false,
        isOption: false,
      }, tx));
    };

    months.forEach((mo, idx) => {
      const mRet = macroRets[idx] ?? 0.012;
      const stmtAccounts = [];
      let totBeg = 0, totAdd = 0, totWdr = 0, totChg = 0, totEnd = 0, totDiv = 0, totInt = 0;

      for (const a of acctsSpec) {
        const beg = runningBal[a.id];
        const addAmt = a.monthlyAdd > 0 ? +(a.monthlyAdd * (0.94 + rand() * 0.14)).toFixed(2) : 0;
        let wdrAmt = 0;
        if (a.id === "Z99201442" && (idx % 3 === 1)) wdrAmt = +(1150 + rand() * 650).toFixed(2);
        if (a.id === "Z18429104" && idx === 14) wdrAmt = 6500; // Tax payment withdrawal

        const beta = a.taxBucket === "cash" ? 0.0 : (a.id === "Z18429104" ? 1.28 : (a.id === "234918201" ? 1.12 : 0.92));
        const noise = (rand() - 0.48) * 0.012;
        const rate = a.taxBucket === "cash" ? 0.0038 : (a.growthBase * 0.35 + mRet * beta + noise);
        const divAmt = (mo.m % 3 === 0 && a.taxBucket !== "cash") ? +(beg * 0.0048).toFixed(2) : 0;
        const intAmt = +(beg * (a.taxBucket === "cash" ? 0.0038 : 0.0005)).toFixed(2);
        const mktChg = +(beg * rate).toFixed(2);
        const end = +(beg + addAmt - wdrAmt + mktChg).toFixed(2);
        runningBal[a.id] = end;

        totBeg += beg;
        totAdd += addAmt;
        totWdr += wdrAmt;
        totChg += mktChg;
        totEnd += end;
        totDiv += divAmt;
        totInt += intAmt;

        stmtAccounts.push({
          accountId: a.id,
          accountName: a.name,
          accountNumber: maskAccountNumber(a.number),
          beginningValue: +beg.toFixed(2),
          additions: addAmt,
          withdrawals: wdrAmt ? -wdrAmt : 0,
          changeInValue: mktChg,
          endingValue: end,
        });

        vault.balanceHistory.push({
          date: mo.endIso,
          accountId: a.id,
          balance: end,
          source: "statement_pdf",
        });

        if (addAmt > 0) {
          addTx({
            date: mo.midIso,
            accountId: a.id,
            accountName: a.name,
            action: a.type === "401(k)"
              ? "EMPLOYER & PAYROLL CONTRIBUTION"
              : (a.taxBucket === "cash" ? "DEPOSIT: PAYROLL DIRECT DEPOSIT" : "ELECTRONIC FUNDS TRANSFER RECEIVED"),
            category: "contribution",
            symbol: "",
            description: a.taxBucket === "cash" ? "Payroll Direct Deposit" : "ACH Contribution",
            quantity: 0,
            price: 0,
            amount: addAmt,
          });
        }
        if (wdrAmt > 0) {
          const demoMerchants = [
            "TRADER JOES GROCERY",
            "STARBUCKS COFFEE & DINING",
            "TARGET STORE",
            "XFINITY INTERNET UTILITY",
            "DELTA AIRLINES TRAVEL",
            "SHELL OIL GAS",
          ];
          const mDesc = a.id === "Z18429104"
            ? "ELECTRONIC FUNDS TRANSFER PAID (ESTIMATED TAX)"
            : demoMerchants[Math.floor(idx / 3) % demoMerchants.length];
          addTx({
            date: `${mo.ym}-22`,
            accountId: a.id,
            accountName: a.name,
            action: mDesc,
            category: a.taxBucket === "cash" ? "spending" : "withdrawal",
            symbol: "",
            description: mDesc,
            quantity: 0,
            price: 0,
            amount: -wdrAmt,
          });
        }
        if (divAmt > 0) {
          const divSym = a.id === "Z18429104" ? "VOO" : (a.id === "234918201" ? "SCHD" : (a.id === "241098312" ? "VTI" : "FXAIX"));
          addTx({
            date: `${mo.ym}-26`,
            accountId: a.id,
            accountName: a.name,
            action: `DIVIDEND RECEIVED ${divSym}`,
            category: "dividend",
            symbol: divSym,
            description: `${divSym} Quarterly Dividend`,
            quantity: 0,
            price: 0,
            amount: divAmt,
          });
        }
        if (intAmt > 0) {
          addTx({
            date: mo.endIso,
            accountId: a.id,
            accountName: a.name,
            action: "DIVIDEND RECEIVED FIDELITY GOVERNMENT MONEY MARKET (SPAXX)",
            category: "interest",
            symbol: "SPAXX",
            description: "FIDELITY GOVERNMENT MONEY MARKET",
            quantity: 0,
            price: 0,
            amount: intAmt,
          });
        }
      }

      vault.statements.push({
        id: `demo_stmt_${mo.ym.replace("-", "")}`,
        filename: `Statement_${mo.ym}.pdf`,
        periodStart: mo.startIso,
        periodEnd: mo.endIso,
        month: mo.ym,
        pageCount: 14,
        beginningValue: +totBeg.toFixed(2),
        additions: +totAdd.toFixed(2),
        withdrawals: totWdr ? +(-totWdr).toFixed(2) : 0,
        changeInValue: +totChg.toFixed(2),
        endingValue: +totEnd.toFixed(2),
        dividends: +totDiv.toFixed(2),
        interest: +totInt.toFixed(2),
        realizedGainLoss: 0,
        accounts: stmtAccounts,
        hasPdf: false,
        parsedOk: true,
        textPreview: `Fidelity Investments — Consolidated Monthly Statement\nStatement Period: ${fmtShortDate(mo.startIso)} - ${fmtShortDate(mo.endIso)}\nBeginning Portfolio Value: ${fmtMoney(totBeg)}\nAdditions: ${fmtMoney(totAdd)}\nEnding Portfolio Value: ${fmtMoney(totEnd)}`,
        importedAt: "2026-12-21T16:30:00Z",
      });
    });

    vault.statements.reverse();

    // Realistic swing / active trades across Individual & Roth accounts for FIFO Trading P&L
    const sampleTrades = [
      ["2025-02-10", "2025-04-18", "Z18429104", "Individual - TOD", "NVDA", "NVIDIA CORP", 140, 118.40, 134.80],
      ["2025-03-04", "2025-05-12", "Z18429104", "Individual - TOD", "MSFT", "MICROSOFT CORP", 45, 398.50, 434.20],
      ["2025-04-08", "2025-05-29", "Z18429104", "Individual - TOD", "AMD",  "ADVANCED MICRO DEVICES", 90, 152.20, 136.40],
      ["2025-06-11", "2025-08-22", "Z18429104", "Individual - TOD", "AVGO", "BROADCOM INC", 60, 168.00, 194.50],
      ["2025-07-15", "2025-09-18", "234918201", "Roth IRA",         "QQQ",  "INVESCO QQQ TRUST", 35, 472.10, 504.60],
      ["2025-09-05", "2025-10-28", "Z18429104", "Individual - TOD", "FBTC", "FIDELITY WISE ORIGIN BITCOIN", 220, 58.20, 74.90],
      ["2025-10-14", "2025-11-24", "Z18429104", "Individual - TOD", "TSLA", "TESLA INC", 40, 264.00, 241.50],
      ["2025-11-19", "2026-01-27", "Z18429104", "Individual - TOD", "META", "META PLATFORMS INC", 28, 568.00, 642.30],
      ["2026-01-14", "2026-03-19", "Z18429104", "Individual - TOD", "AMZN", "AMAZON.COM INC", 85, 212.40, 236.90],
      ["2026-02-20", "2026-04-16", "234918201", "Roth IRA",         "SMH",  "VANECK SEMICONDUCTOR ETF", 50, 248.20, 231.80],
      ["2026-04-22", "2026-07-09", "Z18429104", "Individual - TOD", "NVDA", "NVIDIA CORP", 120, 126.50, 158.90],
      ["2026-06-05", "2026-08-27", "Z18429104", "Individual - TOD", "AAPL", "APPLE INC", 70, 214.00, 238.40],
      ["2026-07-18", "2026-09-30", "Z18429104", "Individual - TOD", "PLTR", "PALANTIR TECHNOLOGIES", 180, 48.20, 62.75],
      ["2026-08-19", "2026-10-15", "Z18429104", "Individual - TOD", "COIN", "COINBASE GLOBAL INC", 45, 224.00, 204.60],
      ["2026-09-24", "2026-11-18", "234918201", "Roth IRA",         "VOO",  "VANGUARD S&P 500 ETF", 24, 526.00, 561.40],
      ["2026-10-10", "2026-12-08", "Z18429104", "Individual - TOD", "GOOGL","ALPHABET INC CL A", 95, 174.50, 198.20],
    ];

    for (const [bDt, sDt, aid, aname, sym, desc, qty, bPx, sPx] of sampleTrades) {
      addTx({
        date: bDt,
        accountId: aid,
        accountName: aname,
        action: `YOU BOUGHT ${desc} (${sym}) (Cash)`,
        category: "trade_buy",
        symbol: sym,
        description: desc,
        quantity: qty,
        price: bPx,
        amount: -(qty * bPx),
      });
      const fee = +(qty * sPx * 0.000028).toFixed(2);
      addTx({
        date: sDt,
        accountId: aid,
        accountName: aname,
        action: `YOU SOLD ${desc} (${sym}) (Cash)`,
        category: "trade_sell",
        symbol: sym,
        description: desc,
        quantity: -qty,
        price: sPx,
        fees: fee,
        amount: +(qty * sPx - fee).toFixed(2),
      });
    }

    // Current positions calibrated exactly to each account's ending 2026-12 balance
    const holdingTemplates = {
      Z18429104: [
        ["VOO",   "VANGUARD S&P 500 ETF",          0.26, 568.40, 0.31,  0.62],
        ["NVDA",  "NVIDIA CORPORATION",            0.19, 162.80, 0.58,  1.84],
        ["MSFT",  "MICROSOFT CORPORATION",         0.14, 456.20, 0.27,  0.45],
        ["QQQ",   "INVESCO QQQ TRUST SRS 1",       0.12, 528.90, 0.29,  0.81],
        ["AAPL",  "APPLE INC",                     0.09, 244.10, 0.24, -0.34],
        ["FBTC",  "FIDELITY WISE ORIGIN BITCOIN",  0.07,  84.60, 0.44,  2.15],
        ["SGOV",  "ISHARES 0-3 MONTH TREASURY ETF",0.06, 100.42, 0.01,  0.02],
        ["SPAXX", "FIDELITY GOVERNMENT MONEY MARKET", 0.07, 1.00, 0.00, 0.00],
      ],
      "234918201": [
        ["VOO",   "VANGUARD S&P 500 ETF",          0.42, 568.40, 0.34,  0.62],
        ["QQQM",  "INVESCO NASDAQ 100 ETF",        0.25, 218.50, 0.31,  0.84],
        ["SCHD",  "SCHWAB US DIVIDEND EQUITY ETF", 0.16,  86.40, 0.18, -0.18],
        ["AVGO",  "BROADCOM INC",                  0.12, 212.40, 0.49,  1.28],
        ["SPAXX", "FIDELITY GOVERNMENT MONEY MARKET", 0.05, 1.00, 0.00, 0.00],
      ],
      "234918209": [
        ["FXAIX", "FIDELITY 500 INDEX FUND",       0.50, 214.80, 0.36,  0.61],
        ["FSPSX", "FIDELITY INTERNATIONAL INDEX",  0.22,  56.90, 0.17, -0.22],
        ["FXNAX", "FIDELITY US BOND INDEX FUND",   0.17,  10.48, 0.04,  0.11],
        ["GLD",   "SPDR GOLD SHARES",              0.08, 254.20, 0.29,  0.54],
        ["SPAXX", "FIDELITY GOVERNMENT MONEY MARKET", 0.03, 1.00, 0.00, 0.00],
      ],
      "884102931": [
        ["FXAIX", "FIDELITY 500 INDEX FUND",       0.54, 214.80, 0.39,  0.61],
        ["FSKAX", "FIDELITY TOTAL MARKET INDEX",   0.22, 174.10, 0.33,  0.58],
        ["FTIHX", "FIDELITY TOTAL INTL INDEX",     0.14,  15.62, 0.15, -0.19],
        ["FXNAX", "FIDELITY US BOND INDEX FUND",   0.10,  10.48, 0.03,  0.11],
      ],
      "241098312": [
        ["VTI",   "VANGUARD TOTAL STOCK MKT ETF",  0.66, 304.20, 0.28,  0.57],
        ["VXUS",  "VANGUARD TOTAL INTL STOCK ETF", 0.22,  65.40, 0.14, -0.24],
        ["SPAXX", "FIDELITY GOVERNMENT MONEY MARKET", 0.12, 1.00, 0.00, 0.00],
      ],
      Z99201442: [
        ["SPAXX", "FIDELITY GOVERNMENT MONEY MARKET", 0.62, 1.00, 0.00, 0.00],
        ["SGOV",  "ISHARES 0-3 MONTH TREASURY ETF",   0.38, 100.42, 0.01, 0.02],
      ],
    };

    const asOf = "2026-12-21";
    for (const a of acctsSpec) {
      const targetTot = runningBal[a.id];
      const tpl = holdingTemplates[a.id];
      let sumVal = 0, sumCash = 0, sumInv = 0, sumCost = 0, sumDay = 0, sumTot = 0;

      tpl.forEach(([sym, desc, wt, lastPx, gainRatio, dayPct], idx) => {
        const val = idx === tpl.length - 1 ? +(targetTot - sumVal).toFixed(2) : +(targetTot * wt).toFixed(2);
        const isCore = MONEY_MARKET_SET.has(sym);
        const qty = isCore ? val : +(val / lastPx).toFixed(4);
        const cost = isCore ? val : +(val / (1 + gainRatio)).toFixed(2);
        const totGl = +(val - cost).toFixed(2);
        const totPct = cost ? +((totGl / cost) * 100).toFixed(2) : 0;
        const dayGl = +(val * (dayPct / 100)).toFixed(2);
        const cls = isCore ? "Cash & Core" : classifyAssetClass(sym, desc, "Cash");

        sumVal += val;
        if (isCore || cls === "Cash & Core") sumCash += val;
        else sumInv += val;
        sumCost += cost;
        sumDay += dayGl;
        sumTot += totGl;

        vault.positions.push({
          accountId: a.id,
          accountName: a.name,
          symbol: sym,
          description: desc,
          quantity: qty,
          lastPrice: lastPx,
          lastPriceChange: +(lastPx * (dayPct / 100)).toFixed(2),
          currentValue: val,
          dayGain: dayGl,
          dayGainPct: dayPct,
          dayGainSource: "broker",
          totalGain: totGl,
          totalGainPct: totPct,
          percentOfAccount: +(wt * 100).toFixed(1),
          costBasis: cost,
          avgCost: qty ? +(cost / qty).toFixed(2) : 0,
          openTime: months[Math.min(months.length - 1, (idx * 3 + 1) % 12)].midIso,
          openPrice: qty ? +(cost / qty).toFixed(2) : lastPx,
          holdingType: "Cash",
          assetClass: cls,
          isCoreCash: isCore,
          asOf,
        });
      });

      vault.accounts[a.id] = {
        id: a.id,
        number: a.number,
        maskedNumber: maskAccountNumber(a.number),
        name: a.name,
        type: a.type,
        taxBucket: a.taxBucket,
        institution: a.institution || "Fidelity",
        currentValue: +sumVal.toFixed(2),
        cashValue: +sumCash.toFixed(2),
        investedValue: +sumInv.toFixed(2),
        costBasis: +sumCost.toFixed(2),
        dayGain: +sumDay.toFixed(2),
        dayGainSource: "broker",
        totalGain: +sumTot.toFixed(2),
        asOf,
      };
    }

    vault.transactions.sort((a, b) => (a.date < b.date ? -1 : a.date > b.date ? 1 : a.id.localeCompare(b.id)));
    vault.balanceHistory.sort((a, b) => (a.date < b.date ? -1 : a.date > b.date ? 1 : a.accountId.localeCompare(b.accountId)));
    vault.imports = [
      { id: "demo_pos", filename: "Portfolio_Positions_Dec-21-2026.csv", kind: "positions_csv", rowsAdded: vault.positions.length, rowsSkippedDup: 0, accounts: Object.keys(vault.accounts), importedAt: "2026-12-21T16:30:00Z" },
      { id: "demo_act", filename: "Accounts_History_2025-2026.csv", kind: "activity_csv", rowsAdded: vault.transactions.length, rowsSkippedDup: 0, accounts: Object.keys(vault.accounts), importedAt: "2026-12-21T16:30:00Z" },
      { id: "demo_stm", filename: "24 Monthly Statements (Sample)", kind: "statement_pdf", rowsAdded: vault.statements.length, rowsSkippedDup: 0, accounts: Object.keys(vault.accounts), importedAt: "2026-12-21T16:30:00Z" },
    ];
    vault.updatedAt = "2026-12-21T16:30:00Z";
    return vault;
  }
