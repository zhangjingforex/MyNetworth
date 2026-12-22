  // --- US Nationwide Net Worth Rank (Federal Reserve SCF + Quarterly DFA Auto-Updater) ---
  // Uses live server-cached Federal Reserve benchmarks when available, falling back seamlessly
  // to the verified 2025 SCF + 2026:Q3 DFA bundle embedded in SCHEMA.fedBenchmarks.
  const US_NW_COHORT_ORDER = ["all", "u35", "35_44", "45_54", "55_64", "65_74", "75p"];

  const FALLBACK_FED_BENCHMARKS = {
    source: "bundled",
    scfYear: 2025,
    dfaQuarter: "2026:Q3",
    dfaBaseQuarter: "2025:Q2",
    lastCheckedAt: null,
    lastUpdatedAt: null,
    scfCohorts: {
      all: {
        key: "all",
        label: "All US Households",
        shortLabel: "All US",
        households: 134950000,
        householdsLabel: "135.0M",
        mean: 1231997,
        median: 216100,
        points: [
          [1, -71250], [5, -8700], [10, 210], [20, 13100], [25, 27900],
          [30, 55200], [50, 216100], [75, 813000], [80, 1084300],
          [90, 2538520], [95, 4937390], [98, 10064700], [99, 16269700],
          [99.5, 22878100], [99.9, 63983000],
        ],
      },
    },
    dfaCohorts: null,
  };

  const US_RANK_TIERS = [
    { pct: 25, label: "Top 75%", short: "25th" },
    { pct: 50, label: "Median (Top 50%)", short: "Median" },
    { pct: 75, label: "Top 25%", short: "Top 25%" },
    { pct: 90, label: "Top 10%", short: "Top 10%" },
    { pct: 95, label: "Top 5%", short: "Top 5%" },
    { pct: 98, label: "Top 2%", short: "Top 2%" },
    { pct: 99, label: "Top 1%", short: "Top 1%" },
    { pct: 99.5, label: "Top 0.5%", short: "Top 0.5%" },
    { pct: 99.9, label: "Top 0.1%", short: "Top 0.1%" },
  ];

  function getActiveFedBenchmarks() {
    if (APP && APP.fedBenchmarks && APP.fedBenchmarks.scfCohorts && APP.fedBenchmarks.scfCohorts.all) {
      return APP.fedBenchmarks;
    }
    if (SCHEMA && SCHEMA.fedBenchmarks && SCHEMA.fedBenchmarks.scfCohorts && SCHEMA.fedBenchmarks.scfCohorts.all) {
      return SCHEMA.fedBenchmarks;
    }
    return FALLBACK_FED_BENCHMARKS;
  }

  function fmtFedQuarterShort(qStr) {
    return String(qStr || "").replace(":", " ");
  }

  function getUsRankCohort(cohortKey, basis = null) {
    const fed = getActiveFedBenchmarks();
    const effBasis = basis || (APP && APP.rankBasis) || "dfa";
    const useDfa = effBasis === "dfa" && fed.dfaCohorts && fed.dfaCohorts.all;
    const map = useDfa ? fed.dfaCohorts : fed.scfCohorts;
    return map[cohortKey] || map.all || FALLBACK_FED_BENCHMARKS.scfCohorts.all;
  }

  function _tailParetoAlpha(pts) {
    const n = pts.length;
    if (n < 2) return 1.5;
    const [pA, vA] = pts[n - 2];
    const [pB, vB] = pts[n - 1];
    if (!(vA > 0 && vB > vA)) return 1.5;
    const raw = (Math.log(100 - pA) - Math.log(100 - pB)) / (Math.log(vB) - Math.log(vA));
    return Math.max(1.0, Math.min(2.5, Number.isFinite(raw) ? raw : 1.5));
  }

  function usRankThresholdAt(cohort, pct) {
    const c = typeof cohort === "string" ? getUsRankCohort(cohort) : (cohort || getUsRankCohort("all"));
    const pts = c.points;
    const p = Math.max(0.1, Math.min(99.99, Number(pct) || 0));
    if (p <= pts[0][0]) {
      const slope = (pts[1][1] - pts[0][1]) / Math.max(1e-6, pts[1][0] - pts[0][0]);
      return pts[0][1] - (pts[0][0] - p) * slope * 0.5;
    }
    const last = pts[pts.length - 1];
    if (p >= last[0]) {
      const alpha = _tailParetoAlpha(pts);
      const ratio = (100 - last[0]) / Math.max(0.01, 100 - p);
      return last[1] * Math.pow(ratio, 1 / alpha);
    }
    for (let i = 0; i < pts.length - 1; i++) {
      const [p0, v0] = pts[i];
      const [p1, v1] = pts[i + 1];
      if (p >= p0 && p <= p1) {
        if (p0 >= 90 && v0 > 0 && v1 > 0) {
          const s0 = Math.log(100 - p0);
          const s1 = Math.log(100 - p1);
          const t = (Math.log(100 - p) - s0) / (s1 - s0);
          return Math.exp(Math.log(v0) + t * (Math.log(v1) - Math.log(v0)));
        }
        if (v0 > 0 && v1 > 0) {
          const t = (p - p0) / (p1 - p0);
          return Math.exp(Math.log(v0) + t * (Math.log(v1) - Math.log(v0)));
        }
        const t = (p - p0) / (p1 - p0);
        return v0 + t * (v1 - v0);
      }
    }
    return last[1];
  }

  function usRankPercentileFor(cohort, netWorth) {
    const c = typeof cohort === "string" ? getUsRankCohort(cohort) : (cohort || getUsRankCohort("all"));
    const pts = c.points;
    const val = Number.isFinite(netWorth) ? netWorth : 0;
    if (val <= pts[0][1]) {
      const slope = (pts[1][1] - pts[0][1]) / Math.max(1e-6, pts[1][0] - pts[0][0]);
      const p = pts[0][0] - (pts[0][1] - val) / Math.max(1, slope * 0.5);
      return Math.max(0.1, Math.min(pts[0][0], p));
    }
    const last = pts[pts.length - 1];
    if (val >= last[1]) {
      const alpha = _tailParetoAlpha(pts);
      const topPct = Math.max(0.01, (100 - last[0]) * Math.pow(last[1] / Math.max(last[1], val), alpha));
      return Math.min(99.99, 100 - topPct);
    }
    for (let i = 0; i < pts.length - 1; i++) {
      const [p0, v0] = pts[i];
      const [p1, v1] = pts[i + 1];
      if (val >= v0 && val <= v1) {
        if (v1 === v0) return p0;
        if (p0 >= 90 && v0 > 0 && v1 > 0) {
          const t = (Math.log(val) - Math.log(v0)) / (Math.log(v1) - Math.log(v0));
          const s0 = Math.log(100 - p0);
          const s1 = Math.log(100 - p1);
          return Math.max(p0, Math.min(p1, 100 - Math.exp(s0 + t * (s1 - s0))));
        }
        if (v0 > 0 && v1 > 0) {
          const t = (Math.log(val) - Math.log(v0)) / (Math.log(v1) - Math.log(v0));
          return p0 + t * (p1 - p0);
        }
        const t = (val - v0) / (v1 - v0);
        return p0 + t * (p1 - p0);
      }
    }
    return last[0];
  }

  function fmtPublicUsdCompact(val) {
    if (!Number.isFinite(val)) return "--";
    const abs = Math.abs(val);
    const sign = val < 0 ? "-" : "";
    if (abs >= 1e9) return `${sign}$${(abs / 1e9).toFixed(2)}B`;
    if (abs >= 1e7) return `${sign}$${(abs / 1e6).toFixed(1)}M`;
    if (abs >= 1e6) return `${sign}$${(abs / 1e6).toFixed(2)}M`;
    if (abs >= 1e4) return `${sign}$${(abs / 1e3).toFixed(0)}K`;
    if (abs >= 1e3) return `${sign}$${(abs / 1e3).toFixed(1)}K`;
    return `${sign}$${Math.round(abs).toLocaleString("en-US")}`;
  }

  function fmtPercentileOrdinal(pct) {
    const decimals = pct >= 99 ? 2 : 1;
    const rounded = Number(pct.toFixed(decimals));
    if (!Number.isInteger(rounded)) {
      return `${rounded.toFixed(decimals)}th`;
    }
    const intPart = Math.round(rounded);
    const mod100 = intPart % 100;
    let suf = "th";
    if (mod100 < 11 || mod100 > 13) {
      if (intPart % 10 === 1) suf = "st";
      else if (intPart % 10 === 2) suf = "nd";
      else if (intPart % 10 === 3) suf = "rd";
    }
    return `${intPart}${suf}`;
  }

  function fmtTopPctLabel(topPct) {
    if (topPct < 1) return `Top ${topPct.toFixed(2)}%`;
    return `Top ${topPct.toFixed(1)}%`;
  }

  function fmtHouseholdRank(rankNum) {
    const r = Math.max(1, Math.round(rankNum));
    if (r >= 1e6) return `~#${(r / 1e6).toFixed(r >= 1e7 ? 1 : 2)}M`;
    if (r >= 1e5) return `~#${(r / 1e3).toFixed(0)}K`;
    return `~#${r.toLocaleString("en-US")}`;
  }

  function computeUsNetWorthRank(netWorth, cohortKey = "all", basis = null) {
    const fed = getActiveFedBenchmarks();
    const effBasis = basis || (APP && APP.rankBasis) || "dfa";
    const activeBasis = (effBasis === "dfa" && fed.dfaCohorts && fed.dfaCohorts.all) ? "dfa" : "scf";
    const cohort = getUsRankCohort(cohortKey, activeBasis);
    const nw = Number.isFinite(netWorth) ? netWorth : 0;
    const percentile = usRankPercentileFor(cohort, nw);
    const topPct = Math.max(0.01, 100 - percentile);
    const approxRank = Math.max(1, Math.round(cohort.households * (topPct / 100)));

    const tiers = US_RANK_TIERS.map((t) => ({
      pct: t.pct,
      label: t.label,
      short: t.short,
      threshold: usRankThresholdAt(cohort, t.pct),
    }));

    let currentTier = null;
    let nextTier = null;
    for (let i = 0; i < tiers.length; i++) {
      if (nw >= tiers[i].threshold) {
        currentTier = tiers[i];
      } else {
        nextTier = tiers[i];
        break;
      }
    }

    let milestone = null;
    if (nextTier) {
      const floorVal = currentTier ? currentTier.threshold : Math.min(0, nw);
      const span = Math.max(1, nextTier.threshold - floorVal);
      const prog = Math.max(0, Math.min(100, ((nw - floorVal) / span) * 100));
      milestone = {
        achievedTop: false,
        nextLabel: nextTier.label,
        nextShort: nextTier.short,
        nextPct: nextTier.pct,
        targetThreshold: nextTier.threshold,
        prevLabel: currentTier ? currentTier.short : "Start",
        prevThreshold: floorVal,
        remaining: Math.max(0, nextTier.threshold - nw),
        progressPct: prog,
      };
    } else {
      const topTier = tiers[tiers.length - 1];
      milestone = {
        achievedTop: true,
        nextLabel: topTier.label,
        nextShort: topTier.short,
        nextPct: topTier.pct,
        targetThreshold: topTier.threshold,
        prevLabel: topTier.short,
        prevThreshold: topTier.threshold,
        remaining: 0,
        progressPct: 100,
      };
    }

    const headline = percentile >= 50
      ? fmtTopPctLabel(topPct)
      : `${fmtPercentileOrdinal(percentile)} Pct`;

    const scfYear = Number(fed.scfYear) || 2025;
    const dfaQuarter = String(fed.dfaQuarter || "");
    const sourceTag = activeBasis === "dfa" && dfaQuarter
      ? `Fed ${fmtFedQuarterShort(dfaQuarter)} DFA`
      : `Fed ${scfYear} SCF`;

    return {
      cohort,
      basis: activeBasis,
      scfYear,
      dfaQuarter,
      sourceTag,
      fedSource: fed.source || "bundled",
      lastCheckedAt: fed.lastCheckedAt || null,
      lastError: fed.lastError || null,
      netWorth: nw,
      percentile,
      topPct,
      headline,
      topLabel: fmtTopPctLabel(topPct),
      pctOrdinal: fmtPercentileOrdinal(percentile),
      approxRank,
      rankLabel: fmtHouseholdRank(approxRank),
      medianMultiple: cohort.median > 0 ? nw / cohort.median : null,
      meanMultiple: cohort.mean > 0 ? nw / cohort.mean : null,
      tiers,
      currentTier,
      nextTier,
      milestone,
    };
  }
