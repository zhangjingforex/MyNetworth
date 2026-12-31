  // --- Safe DOM Helpers, Formatters, Privacy Mask & CSV Utilities ---
  function clearEl(node) {
    if (!node) return;
    while (node.firstChild) node.removeChild(node.firstChild);
  }

  function el(tag, attrs = null, children = null) {
    const node = document.createElement(tag);
    if (attrs) {
      for (const [k, v] of Object.entries(attrs)) {
        if (v === null || v === undefined || v === false) continue;
        if (k === "class" || k === "className") node.className = String(v);
        else if (k === "text") node.textContent = nwTr(String(v));
        else if (k === "style" && typeof v === "object") Object.assign(node.style, v);
        else if (k === "dataset" && typeof v === "object") {
          for (const [dk, dv] of Object.entries(v)) node.dataset[dk] = String(dv);
        } else if (k.startsWith("on") && typeof v === "function") {
          node.addEventListener(k.slice(2).toLowerCase(), v);
        } else if (v === true) {
          node.setAttribute(k, "");
        } else if (k === "title" || k === "placeholder" || k === "aria-label") {
          node.setAttribute(k, nwTr(String(v)));
        } else {
          node.setAttribute(k, String(v));
        }
      }
    }
    if (children !== null && children !== undefined) {
      const list = Array.isArray(children) ? children : [children];
      for (const child of list) {
        if (child === null || child === undefined || child === false) continue;
        node.appendChild(typeof child === "string" || typeof child === "number"
          ? document.createTextNode(typeof child === "string" ? nwTr(child) : String(child))
          : child);
      }
    }
    return node;
  }

  function pad2(n) {
    return String(n).padStart(2, "0");
  }

  function todayIso() {
    const d = new Date();
    return `${d.getFullYear()}-${pad2(d.getMonth() + 1)}-${pad2(d.getDate())}`;
  }

  function parseDateIso(raw) {
    const s = String(raw || "").trim();
    if (!s || s.length > 48) return "";
    let m = /(\d{4})-(\d{1,2})-(\d{1,2})/.exec(s);
    if (m) {
      const y = +m[1], mo = +m[2], dy = +m[3];
      if (y >= 1970 && y <= 2100 && mo >= 1 && mo <= 12 && dy >= 1 && dy <= 31) {
        return `${y}-${pad2(mo)}-${pad2(dy)}`;
      }
    }
    m = /(\d{1,2})\/(\d{1,2})\/(\d{2,4})/.exec(s);
    if (m) {
      let y = +m[3];
      if (y < 100) y += y >= 70 ? 1900 : 2000;
      const mo = +m[1], dy = +m[2];
      if (y >= 1970 && y <= 2100 && mo >= 1 && mo <= 12 && dy >= 1 && dy <= 31) {
        return `${y}-${pad2(mo)}-${pad2(dy)}`;
      }
    }
    const months = {
      jan: 1, january: 1, feb: 2, february: 2, mar: 3, march: 3, apr: 4, april: 4,
      may: 5, jun: 6, june: 6, jul: 7, july: 7, aug: 8, august: 8,
      sep: 9, sept: 9, september: 9, oct: 10, october: 10, nov: 11, november: 11, dec: 12, december: 12,
    };
    m = /\b(Jan(?:uary)?|Feb(?:ruary)?|Mar(?:ch)?|Apr(?:il)?|May|Jun(?:e)?|Jul(?:y)?|Aug(?:ust)?|Sep(?:t|tember)?|Oct(?:ober)?|Nov(?:ember)?|Dec(?:ember)?)[-.\s]+(\d{1,2}),?[-.\s]+(\d{4})\b/i.exec(s);
    if (m) {
      const mo = months[m[1].toLowerCase()];
      const dy = +m[2], y = +m[3];
      if (mo && y >= 1970 && y <= 2100 && dy >= 1 && dy <= 31) {
        return `${y}-${pad2(mo)}-${pad2(dy)}`;
      }
    }
    m = /^\s*(Jan(?:uary)?|Feb(?:ruary)?|Mar(?:ch)?|Apr(?:il)?|May|Jun(?:e)?|Jul(?:y)?|Aug(?:ust)?|Sep(?:t|tember)?|Oct(?:ober)?|Nov(?:ember)?|Dec(?:ember)?)[-.\s,]+(\d{4})\s*$/i.exec(s);
    if (m) {
      const mo = months[m[1].toLowerCase()];
      const y = +m[2];
      if (mo && y >= 1970 && y <= 2100) return `${y}-${pad2(mo)}-01`;
    }
    m = /^\s*(\d{4})-(\d{1,2})\s*$/.exec(s);
    if (m) {
      const y = +m[1], mo = +m[2];
      if (y >= 1970 && y <= 2100 && mo >= 1 && mo <= 12) return `${y}-${pad2(mo)}-01`;
    }
    return "";
  }

  function isoToMs(iso) {
    if (!iso || iso.length < 10) return 0;
    const [y, m, d] = iso.slice(0, 10).split("-").map(Number);
    return Date.UTC(y, (m || 1) - 1, d || 1);
  }

  const SHORT_MONTHS = ["Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"];

  function fmtShortDate(iso) {
    if (!iso || iso.length < 7) return "--";
    const parts = iso.split("-");
    const y = parts[0];
    if (isZh()) {
      const mo = Number(parts[1]);
      if (parts.length < 3) return `${y}年${mo}月`;
      return `${y}年${mo}月${Number(parts[2])}日`;
    }
    const m = SHORT_MONTHS[Number(parts[1]) - 1] || parts[1];
    if (parts.length < 3) return `${m} ${y}`;
    return `${m} ${Number(parts[2])}, ${y}`;
  }

  function fmtMonthDay(iso) {
    if (!iso || iso.length < 7) return "--";
    const parts = iso.split("-");
    if (isZh()) {
      const mo = Number(parts[1]);
      if (parts.length < 3) return `${parts[0]}年${mo}月`;
      return `${mo}月${Number(parts[2])}日`;
    }
    const m = SHORT_MONTHS[Number(parts[1]) - 1] || parts[1];
    if (parts.length < 3) return `${m} ${parts[0]}`;
    return `${m} ${Number(parts[2])}`;
  }

  function fmtMonthLabel(ym) {
    if (!ym || ym.length < 7) return ym || "";
    const y = ym.slice(0, 4);
    if (isZh()) return `${y.slice(2)}年${Number(ym.slice(5, 7))}月`;
    const m = SHORT_MONTHS[Number(ym.slice(5, 7)) - 1] || ym.slice(5, 7);
    return `${m} '${y.slice(2)}`;
  }

  function fmtLocalDateTime(iso, { style = "pretty", includeSeconds = false } = {}) {
    if (!iso) return "--";
    const s = String(iso).trim();
    if (!s) return "--";
    // Date-only strings (YYYY-MM-DD) should stay calendar dates without timezone shift
    if (/^\d{4}-\d{2}-\d{2}$/.test(s)) {
      return style === "iso" ? s : fmtShortDate(s);
    }
    const dt = new Date(s);
    if (Number.isNaN(dt.getTime())) return s;
    if (style === "iso") {
      const y = dt.getFullYear();
      const mo = pad2(dt.getMonth() + 1);
      const dy = pad2(dt.getDate());
      const hh = pad2(dt.getHours());
      const mm = pad2(dt.getMinutes());
      const sec = includeSeconds ? `:${pad2(dt.getSeconds())}` : "";
      return `${y}-${mo}-${dy} ${hh}:${mm}${sec}`;
    }
    try {
      const opts = {
        month: "short",
        day: "numeric",
        year: "numeric",
        hour: "numeric",
        minute: "2-digit",
        timeZoneName: "short",
      };
      if (includeSeconds) opts.second = "2-digit";
      return new Intl.DateTimeFormat(isZh() ? "zh-CN" : undefined, opts).format(dt);
    } catch (_) {
      return `${dt.getFullYear()}-${pad2(dt.getMonth() + 1)}-${pad2(dt.getDate())} ${pad2(dt.getHours())}:${pad2(dt.getMinutes())}`;
    }
  }

  function parseNumber(raw) {
    if (raw === null || raw === undefined) return NaN;
    let s = String(raw).trim();
    if (!s || s === "--" || s === "-" || s === "N/A" || s === "n/a") return NaN;
    let neg = false;
    if (s.startsWith("(") && s.endsWith(")")) {
      neg = true;
      s = s.slice(1, -1).trim();
    }
    s = s.replace(/[$,%\s]/g, "");
    if (!s) return NaN;
    const v = Number(s);
    if (!Number.isFinite(v)) return NaN;
    return neg ? -Math.abs(v) : v;
  }

  function isPrivacyOn() {
    return Boolean(window.__NW_PRIVACY_ON__);
  }

  function isAccountNameHidden() {
    if (window.__NW_PRIVACY_ON__) return true;
    return window.__NW_HIDE_ACCT_NAMES__ !== false;
  }

  function fmtMoney(val, { signed = false, decimals = 2, compact = false } = {}) {
    if (isPrivacyOn()) {
      if (signed && Number.isFinite(val)) return val >= 0 ? "+$••••" : "-$••••";
      return "$••••";
    }
    if (!Number.isFinite(val)) return "--";
    const abs = Math.abs(val);
    const sign = val < 0 ? "-" : (signed && val > 0 ? "+" : "");
    if (compact) {
      if (abs >= 1e15) return `${sign}$${abs.toExponential(1)}`;
      if (abs >= 1e12) return `${sign}$${(abs / 1e12).toFixed(2)}T`;
      if (abs >= 1e9) return `${sign}$${(abs / 1e9).toFixed(2)}B`;
      if (abs >= 1e6) return `${sign}$${(abs / 1e6).toFixed(2)}M`;
      if (abs >= 1e4) return `${sign}$${(abs / 1e3).toFixed(1)}K`;
      if (abs >= 1e3) return `${sign}$${(abs / 1e3).toFixed(2)}K`;
      return `${sign}$${abs.toFixed(0)}`;
    }
    return `${sign}$${abs.toLocaleString("en-US", { minimumFractionDigits: decimals, maximumFractionDigits: decimals })}`;
  }

  function fmtPct(val, { signed = true, decimals = 2 } = {}) {
    if (!Number.isFinite(val)) return "--";
    const sign = val > 0 && signed ? "+" : "";
    return `${sign}${val.toFixed(decimals)}%`;
  }

  function fmtQty(val) {
    if (isPrivacyOn()) return "•••";
    if (!Number.isFinite(val)) return "--";
    const abs = Math.abs(val);
    if (Math.abs(abs - Math.round(abs)) < 1e-4) return Math.round(val).toLocaleString("en-US");
    if (abs >= 100) return val.toLocaleString("en-US", { maximumFractionDigits: 2 });
    return val.toLocaleString("en-US", { maximumFractionDigits: 4 });
  }

  function fmtPrice(val) {
    if (!Number.isFinite(val)) return "--";
    return `$${val.toLocaleString("en-US", { minimumFractionDigits: 2, maximumFractionDigits: 2 })}`;
  }

  function extractAccountHint(accountName, explicitNum = "") {
    const num = String(explicitNum || "").trim();
    if (num) {
      const m4 = /(\d{4})$/.exec(num);
      return { acctNum: num, last4: m4 ? m4[1] : "" };
    }
    const name = String(accountName || "").trim();
    const mFull = /\b([A-Z]\d{6,10}|\d{7,10})\b/.exec(name);
    if (mFull) {
      const found = mFull[1];
      return { acctNum: found, last4: /^\d{4}$/.test(found.slice(-4)) ? found.slice(-4) : "" };
    }
    const m4 = /(?:ending\s+in|[-–—#])\s*(\d{4})\b/i.exec(name);
    if (m4) return { acctNum: "", last4: m4[1] };
    return { acctNum: "", last4: "" };
  }

  function extractLast4FromAcct(acct) {
    if (!acct) return "";
    const l4 = String(acct.last4 || "").trim();
    if (/^\d{4}$/.test(l4)) return l4;
    for (const k of ["maskedNumber", "number", "name"]) {
      const s = String(acct[k] || "").trim();
      if (!s) continue;
      const tail = s.slice(-12);
      const m = /(?:^|[^.\d])(\d{4})(?!\d)/.exec(tail);
      if (m) return m[1];
    }
    return "";
  }

  function cleanEmpowerAccountName(rawName) {
    let s = String(rawName || "").trim()
      .replace(/\(\s*\)/g, "")
      .replace(/\s+\(\s*(?=[-–—])/g, " ")
      .replace(/\s{2,}/g, " ")
      .replace(/\s*-\s*$/, "")
      .trim();
    return s || String(rawName || "Empower Account").trim();
  }

  function isMaskedAcctName(name) {
    const s = String(name || "").trim();
    return Boolean(s && /^[X*\u2022]{3,}[A-Za-z0-9._-]{0,6}$/i.test(s));
  }

  function normalizeAccountId(accountNumber, accountName = "", last4 = "") {
    const num = String(accountNumber || "").trim().toUpperCase().replace(/[^A-Z0-9_-]/g, "");
    if (num) return num;
    const rawName = String(accountName || "FIDELITY").trim();
    const slug = rawName.toUpperCase().replace(/[^A-Z0-9]+/g, "_").replace(/^_|_$/g, "");
    if (!slug) return "FIDELITY_MAIN";
    if (slug.length <= 28) return slug;
    const h = hashString(rawName.toLowerCase()).slice(0, 6).toUpperCase();
    if (last4 && /^\d{4}$/.test(last4)) {
      return `${slug.slice(0, 17).replace(/_+$/, "")}_${last4}_${h.slice(0, 4)}`;
    }
    return `${slug.slice(0, 21).replace(/_+$/, "")}_${h}`;
  }

  function maskAccountNumber(num) {
    const s = String(num || "").trim();
    if (s.length <= 4) return s;
    return `•••${s.slice(-4)}`;
  }

  function _resolvePrivacyAccount(acctOrId, fallbackName = "") {
    const byId = (typeof APP !== "undefined" && APP && APP.derived && APP.derived.accountById) || null;
    const vaultAccts = (typeof APP !== "undefined" && APP && APP.vault && APP.vault.accounts) || null;
    if (acctOrId && typeof acctOrId === "object") {
      const id = acctOrId.id || acctOrId.accountId || "";
      if (id && byId && byId[id]) return byId[id];
      if (id && vaultAccts && vaultAccts[id]) return vaultAccts[id];
      if (acctOrId.id || acctOrId.type || acctOrId.taxBucket || acctOrId.kind) return acctOrId;
    } else if (acctOrId) {
      const idStr = String(acctOrId);
      if (byId && byId[idStr]) return byId[idStr];
      if (vaultAccts && vaultAccts[idStr]) return vaultAccts[idStr];
    }
    const nameStr = String(fallbackName || "").trim();
    if (nameStr && typeof APP !== "undefined" && APP && APP.derived && Array.isArray(APP.derived.allAccounts)) {
      const hit = APP.derived.allAccounts.find((a) => a && String(a.name || "").trim() === nameStr);
      if (hit) return hit;
    }
    return null;
  }

  function _privacyAccountTypeLabel(acct, fallbackName = "", fallbackType = "") {
    if (acct && acct.kind) {
      if (acct.kind === "house") return "Real Estate";
      if (acct.kind === "car") return "Vehicle";
      if (acct.valuationMeta && acct.valuationMeta.category) return String(acct.valuationMeta.category);
      return "Fixed Asset";
    }
    let typ = String((acct && acct.type) || fallbackType || "").trim();
    if (!typ && acct && acct.taxBucket && typeof TAX_BUCKET_META !== "undefined" && TAX_BUCKET_META[acct.taxBucket]) {
      typ = TAX_BUCKET_META[acct.taxBucket].short;
    }
    if (!typ && fallbackName && typeof classifyAccountType === "function") {
      const cls = classifyAccountType(fallbackName, "");
      typ = (cls && typeof cls === "object" ? cls.type : (Array.isArray(cls) ? cls[0] : "")) || "";
    }
    return typ || "Account";
  }

  function fmtAccountName(acctOrId, fallbackName = "", fallbackType = "") {
    const rawName = (acctOrId && typeof acctOrId === "object")
      ? String(acctOrId.name || acctOrId.accountName || fallbackName || acctOrId.id || "")
      : String(fallbackName || (typeof acctOrId === "string" ? acctOrId : "") || "");
    const acct = _resolvePrivacyAccount(acctOrId, rawName);
    const targetId = acct && acct.id ? String(acct.id) : (typeof acctOrId === "string" ? acctOrId : "");
    const isFixedAsset = Boolean((acct && acct.kind) || targetId.startsWith("FA_"));
    // Fixed Assets (Houses/Cars) mask only in Privacy Mode;
    // Financial accounts mask when either the Hide Account Names switch OR Privacy Mode is ON.
    if (isFixedAsset ? !isPrivacyOn() : !isAccountNameHidden()) {
      return (acct && acct.name) ? String(acct.name) : rawName;
    }
    const trimmed = rawName.trim();
    if (!trimmed || /^all accounts$/i.test(trimmed) || /^\d+\s+accounts?$/i.test(trimmed)) {
      return trimmed ? nwTr(trimmed) : "";
    }
    const baseType = _privacyAccountTypeLabel(acct, rawName, fallbackType);
    const trType = nwTr(baseType);
    if (targetId && typeof APP !== "undefined" && APP) {
      const pool = (acct && acct.kind && APP.vault && Array.isArray(APP.vault.fixedAssets))
        ? APP.vault.fixedAssets
        : ((APP.derived && Array.isArray(APP.derived.allAccounts)) ? APP.derived.allAccounts : null);
      if (pool) {
        const peers = pool.filter((a) => a && _privacyAccountTypeLabel(a) === baseType);
        if (peers.length > 1) {
          const idx = peers.findIndex((a) => String(a.id) === targetId);
          if (idx >= 0) return `${trType} #${idx + 1} ••••`;
        }
      }
    }
    return `${trType} ••••`;
  }

  function fmtAccountNumber(maskedOrRaw) {
    const s = String(maskedOrRaw || "").trim();
    if (!s) return "";
    if (isPrivacyOn()) return "••••";
    return s;
  }

  function fmtScopeLabel(scope) {
    if (!scope) return nwTr("All Accounts");
    if (scope.kind === "account") {
      return fmtAccountName(scope.value, scope.label || "");
    }
    return nwTr(scope.label || "All Accounts");
  }

  function hashString(str) {
    // Deterministic 64-bit-ish hex string (two FNV-1a lanes) for client-side dedup
    let h1 = 0x811c9dc5;
    let h2 = 0x01000193;
    for (let i = 0; i < str.length; i++) {
      const c = str.charCodeAt(i);
      h1 ^= c;
      h1 = Math.imul(h1, 0x01000193) >>> 0;
      h2 ^= (c + i);
      h2 = Math.imul(h2, 0x85ebca6b) >>> 0;
    }
    return h1.toString(16).padStart(8, "0") + h2.toString(16).padStart(8, "0");
  }

  function parseCsvRfc4180(text) {
    const clean = String(text || "").replace(/^\uFEFF/, "");
    const rows = [];
    let row = [];
    let field = "";
    let inQuotes = false;
    for (let i = 0; i < clean.length; i++) {
      const ch = clean[i];
      if (inQuotes) {
        if (ch === '"') {
          if (clean[i + 1] === '"') { field += '"'; i++; }
          else inQuotes = false;
        } else {
          field += ch;
        }
      } else {
        if (ch === '"') inQuotes = true;
        else if (ch === ",") { row.push(field); field = ""; }
        else if (ch === "\r" || ch === "\n") {
          if (ch === "\r" && clean[i + 1] === "\n") i++;
          row.push(field);
          rows.push(row);
          row = [];
          field = "";
        } else {
          field += ch;
        }
      }
    }
    if (field.length > 0 || row.length > 0) {
      row.push(field);
      rows.push(row);
    }
    return rows;
  }

  function showToast(message, kind = "info", durationMs = 3600) {
    const stack = document.getElementById("toast-stack");
    if (!stack) return;
    const node = el("div", { class: `toast ${kind}`, text: nwTr(String(message || "")) });
    stack.appendChild(node);
    setTimeout(() => {
      node.style.opacity = "0";
      node.style.transition = "opacity 0.2s ease";
      setTimeout(() => node.remove(), 220);
    }, durationMs);
  }
