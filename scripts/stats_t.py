#!/usr/bin/env python3
"""t-based analysis of the PostgreSQL vs ClickHouse measurements (design B).

Replaces the median + bootstrap summary with means of log times and Welch t
intervals, as suggested after the Milestone 2 presentation. No new measurements
are needed: it reads the per-run times already stored in results/runs.csv.

Why log times: query times are right-skewed. On the log scale the distribution
is closer to symmetric, the mean of log times corresponds to the geometric mean,
and ratios become differences:
    log S  = mean log t_PG - mean log t_CH
    log r  = log S(next size) - log S(size)
    log(r3 / r1) = log r3 - log r1
Each (engine, query, size) group is an independent set of runs, so the variances
add up, and the degrees of freedom follow Welch-Satterthwaite.

Outputs (printed and saved to results/):
  1. Warm speedup S per query and size (H1)
  2. Change r between consecutive sizes, warm and cold
  3. Boundary step vs in-memory steps: r3/r1 and r3/r2 (H2, no fixed band)
  4. Memory-limit check: S at SF 4 with 4 GB vs 8 GB
  5. Median-based S next to the t-based S, as a robustness check

Usage (from the project root, virtual environment active):
  python scripts/t_stat.py
  python scripts/t_stat.py --tag final --memcheck-tag memcheck --alpha 0.05
"""
import argparse
from pathlib import Path

import numpy as np
import pandas as pd
from scipy import stats

ROOT = Path(__file__).resolve().parent.parent
RESULTS = ROOT / "results"
QUERIES = ["q1", "q6", "q12", "q14"]
SFS = [1, 2, 4, 10]


# --------------------------------------------------------------------------- data

def load(tag, memcheck_tag):
    df = pd.read_csv(RESULTS / "runs.csv")
    df["tag"] = df["tag"].astype(str)
    df["engine"] = df["engine"].astype(str).str.lower()
    df["design"] = df["design"].astype(str).str.upper()
    df["query"] = df["query"].astype(str).str.lower()
    df["cache"] = df["cache"].astype(str).str.lower()
    df["sf"] = pd.to_numeric(df["sf"]).astype(int)
    df["mem"] = pd.to_numeric(df["mem_limit_gb"]).round().astype(int)
    df["seconds"] = pd.to_numeric(df["seconds"])
    df = df[(df["design"] == "B") & (df["seconds"] > 0)]
    df["lt"] = np.log(df["seconds"])

    main = df[(df["tag"] == tag) & (df["mem"] == 8)]
    mem4 = df[(df["tag"] == memcheck_tag) & (df["mem"] == 4)]
    return main, mem4


def groups(df, cache):
    d = df[df["cache"] == cache]
    g = d.groupby(["query", "sf", "engine"])
    return pd.DataFrame({
        "mean": g["lt"].mean(),
        "var": g["lt"].var(ddof=1),
        "n": g["lt"].count(),
        "median_s": g["seconds"].median(),
    })


# --------------------------------------------------------------------------- statistics

def combine(g, terms):
    """terms: list of (sign, key). Linear combination of group means of log time.

    Returns (estimate, standard error, Welch-Satterthwaite degrees of freedom)."""
    for _, k in terms:
        if k not in g.index:
            return None
    est = sum(s * g.loc[k, "mean"] for s, k in terms)
    v = [g.loc[k, "var"] / g.loc[k, "n"] for _, k in terms]
    se = float(np.sqrt(sum(v)))
    denom = sum(vi ** 2 / (g.loc[k, "n"] - 1) for vi, (_, k) in zip(v, terms))
    dof = float(sum(v) ** 2 / denom) if denom > 0 else np.inf
    return est, se, dof


def summarise(g, terms, alpha, null=0.0):
    """Ratio estimate with (1-alpha) CI and two-sided p-value for log-ratio == null."""
    res = combine(g, terms)
    if res is None:
        return None
    est, se, dof = res
    tcrit = stats.t.ppf(1 - alpha / 2, dof)
    tval = (est - null) / se if se > 0 else np.inf
    p = 2 * stats.t.sf(abs(tval), dof)
    return {"ratio": np.exp(est), "lo": np.exp(est - tcrit * se), "hi": np.exp(est + tcrit * se),
            "t": tval, "df": dof, "p": p}


def logS(q, sf):
    return [(+1, (q, sf, "pg")), (-1, (q, sf, "ch"))]


def neg(terms):
    return [(-s, k) for s, k in terms]


def r_terms(q, a, b):
    return logS(q, b) + neg(logS(q, a))


# --------------------------------------------------------------------------- report

def fmt(name, s):
    if s is None:
        return f"  {name:<26} (missing data)"
    return (f"  {name:<26} {s['ratio']:7.2f}   95% CI [{s['lo']:6.2f}, {s['hi']:6.2f}]"
            f"   t={s['t']:7.2f}  df={s['df']:6.1f}  p={s['p']:.2g}")


def main():
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--tag", default="final", help="campaign tag for the main analysis")
    ap.add_argument("--memcheck-tag", default="memcheck", help="tag of the 4 GB check")
    ap.add_argument("--alpha", type=float, default=0.05, help="1 - confidence level")
    args = ap.parse_args()

    main_df, mem4_df = load(args.tag, args.memcheck_tag)
    if main_df.empty:
        raise SystemExit(f"No design-B runs with tag '{args.tag}' and an 8 GB limit in runs.csv")
    warm, cold = groups(main_df, "warm"), groups(main_df, "cold")
    rows, lines = [], []

    def add(section, query, name, s):
        lines.append(fmt(name, s))
        if s is not None:
            rows.append({"section": section, "query": query, "quantity": name, **s})

    lines.append(f"t-based analysis, tag '{args.tag}', design B, "
                 f"{int((1 - args.alpha) * 100)}% Welch t intervals on log times\n")
    lines.append("Group sizes (warm runs per engine/query/size): "
                 f"{sorted(warm['n'].unique().tolist())}; cold: {sorted(cold['n'].unique().tolist())}\n")

    for q in QUERIES:
        lines.append(f"=== {q.upper()}")
        lines.append(" Warm speedup S (geometric means), H1: CI above 1")
        for sf in SFS:
            add("S_warm", q, f"S SF{sf}", summarise(warm, logS(q, sf), args.alpha))

        lines.append(" Change r between sizes (warm), CI containing 1 = no detectable change")
        for i, (a, b) in enumerate(zip(SFS, SFS[1:]), 1):
            add("r_warm", q, f"r{i} SF{a}->SF{b}", summarise(warm, r_terms(q, a, b), args.alpha))

        lines.append(" Boundary step vs in-memory steps (H2): CI above 1 = boundary step larger")
        r1, r2, r3 = (r_terms(q, a, b) for a, b in zip(SFS, SFS[1:]))
        add("H2", q, "r3 / r1", summarise(warm, r3 + neg(r1), args.alpha))
        add("H2", q, "r3 / r2", summarise(warm, r3 + neg(r2), args.alpha))

        lines.append(" Cold control: r3 when both engines read from disk")
        add("r_cold", q, "cold r3 SF4->SF10", summarise(cold, r3, args.alpha))

        if not mem4_df.empty:
            lines.append(" Memory-limit check at SF 4 (same data): S at 4 GB / S at 8 GB")
            w4 = groups(mem4_df, "warm").rename(index=lambda sf: f"{sf}@4GB", level="sf")
            both = pd.concat([warm, w4])
            add("memcheck", q, "S SF4 @4GB", summarise(both, logS(q, "4@4GB"), args.alpha))
            add("memcheck", q, "S(4GB) / S(8GB)",
                summarise(both, logS(q, "4@4GB") + neg(logS(q, 4)), args.alpha))

        lines.append(" Robustness: median-based S (no interval)")
        for sf in SFS:
            try:
                m = warm.loc[(q, sf, "pg"), "median_s"] / warm.loc[(q, sf, "ch"), "median_s"]
                lines.append(f"  median S SF{sf:<20} {m:7.2f}")
            except KeyError:
                lines.append(f"  median S SF{sf:<20} (missing data)")
        lines.append("")

    text = "\n".join(lines)
    print(text)
    out_txt = RESULTS / f"analysis_t_{args.tag}.txt"
    out_csv = RESULTS / f"analysis_t_{args.tag}.csv"
    out_txt.write_text(text + "\n")
    pd.DataFrame(rows).to_csv(out_csv, index=False)
    print(f"Saved {out_txt.relative_to(ROOT)} and {out_csv.relative_to(ROOT)}")


if __name__ == "__main__":
    main()