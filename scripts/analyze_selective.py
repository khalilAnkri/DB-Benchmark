#!/usr/bin/env python3
"""Analysis of the selective-query extension (design D, warm runs).

For each scale factor and query, compares the original query (from the main
campaign, design D) with its selective variants (one month, one week, one day):
  * geometric-mean time per engine (ms) and median bytes read from storage,
  * speedup S = PostgreSQL / ClickHouse with a 95% Welch t interval on log times,
  * S(variant) / S(original): how much the gap changes when the query reads less,
  * Mann-Whitney U p-value (PG vs CH) and rank-biserial r, Holm-corrected.
Optional:
  --btree-tag   PostgreSQL campaign with a B-tree on d.lineitem(l_shipdate):
                S_btree = PG with B-tree / ClickHouse (same variant)
  --control-tag same variants on design B (no data skipping), to show that a
                narrower filter alone does not reduce the data read.

Usage (project root):
  python scripts/analyze_selective.py
  python scripts/analyze_selective.py --tag selective --orig-tag final \
      --btree-tag selective_btree --control-tag selective_B
Outputs: results/analysis_selective.txt and .csv
"""
import argparse
from pathlib import Path

import numpy as np
import pandas as pd
from scipy import stats

ROOT = Path(__file__).resolve().parent.parent
RESULTS = ROOT / "results"
BASES = ["q1", "q6", "q12", "q14"]
LEVELS = ["orig", "m", "w", "d"]
LEVEL_NAME = {"orig": "original", "m": "1 month", "w": "1 week", "d": "1 day"}


def load():
    df = pd.read_csv(RESULTS / "runs.csv")
    for c in ["tag", "engine", "design", "query", "cache"]:
        df[c] = df[c].astype(str)
    df["engine"] = df["engine"].str.lower()
    df["design"] = df["design"].str.upper()
    df["query"] = df["query"].str.lower()
    df["cache"] = df["cache"].str.lower()
    df["sf"] = pd.to_numeric(df["sf"]).astype(int)
    df["mem"] = pd.to_numeric(df["mem_limit_gb"]).round().astype(int)
    df["seconds"] = pd.to_numeric(df["seconds"])
    df["io"] = pd.to_numeric(df["io_read_bytes"], errors="coerce")
    df = df[(df.cache == "warm") & (df.seconds > 0) & (df.mem == 8)].copy()
    parts = df["query"].str.split("_", n=1, expand=True)
    df["base"] = parts[0]
    df["level"] = parts[1].fillna("orig") if parts.shape[1] > 1 else "orig"
    df["lt"] = np.log(df.seconds)
    return df


def grp(d):
    g = d.groupby(["sf", "base", "level", "engine"])
    return pd.DataFrame({"mean": g.lt.mean(), "var": g.lt.var(ddof=1), "n": g.lt.count(),
                         "io_med": g.io.median()})


def ci(g, terms, alpha=0.05):
    if any(k not in g.index for _, k in terms):
        return None
    est = sum(s * g.loc[k, "mean"] for s, k in terms)
    v = [g.loc[k, "var"] / g.loc[k, "n"] for _, k in terms]
    se = np.sqrt(sum(v))
    den = sum(vi ** 2 / (g.loc[k, "n"] - 1) for vi, (_, k) in zip(v, terms))
    dof = sum(v) ** 2 / den if den > 0 else np.inf
    t = stats.t.ppf(1 - alpha / 2, dof)
    p = 2 * stats.t.sf(abs(est / se), dof) if se > 0 else 0.0
    return np.exp(est), np.exp(est - t * se), np.exp(est + t * se), p


def holm(p):
    p = np.asarray(p, float)
    order, m, adj, run = np.argsort(p), len(p), np.empty(len(p)), 0.0
    for r, i in enumerate(order):
        run = max(run, (m - r) * p[i])
        adj[i] = min(1.0, run)
    return adj


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--tag", default="selective")
    ap.add_argument("--orig-tag", default="final")
    ap.add_argument("--btree-tag", default=None)
    ap.add_argument("--control-tag", default=None)
    args = ap.parse_args()

    df = load()
    sel = df[(df.tag == args.tag) & (df.design == "D")]
    if sel.empty:
        raise SystemExit(f"No warm design-D runs with tag '{args.tag}' in runs.csv")
    orig = df[(df.tag == args.orig_tag) & (df.design == "D") & (df.level == "orig")]
    g = grp(pd.concat([sel, orig]))
    gb = grp(df[(df.tag == args.btree_tag) & (df.design == "D")]) if args.btree_tag else None
    gc = grp(df[(df.tag == args.control_tag) & (df.design == "B")]) if args.control_tag else None

    rows = []
    for sf in sorted(sel.sf.unique()):
        for b in BASES:
            for lv in LEVELS:
                pk, ck = (sf, b, lv, "pg"), (sf, b, lv, "ch")
                if pk not in g.index or ck not in g.index:
                    continue
                S = ci(g, [(+1, pk), (-1, ck)])
                rel = ci(g, [(+1, pk), (-1, ck), (-1, (sf, b, "orig", "pg")), (+1, (sf, b, "orig", "ch"))]) \
                    if lv != "orig" else None
                pg_t = sel if lv != "orig" else orig
                a = pg_t[(pg_t.sf == sf) & (pg_t.base == b) & (pg_t.level == lv) & (pg_t.engine == "pg")].seconds
                c = pg_t[(pg_t.sf == sf) & (pg_t.base == b) & (pg_t.level == lv) & (pg_t.engine == "ch")].seconds
                u = stats.mannwhitneyu(a, c, alternative="two-sided")
                row = {"sf": sf, "query": b, "level": LEVEL_NAME[lv],
                       "pg_ms": 1000 * np.exp(g.loc[pk, "mean"]), "ch_ms": 1000 * np.exp(g.loc[ck, "mean"]),
                       "pg_read_MB": g.loc[pk, "io_med"] / 1e6, "ch_read_MB": g.loc[ck, "io_med"] / 1e6,
                       "S": S[0], "S_lo": S[1], "S_hi": S[2],
                       "S_vs_orig": rel[0] if rel else np.nan, "S_vs_orig_lo": rel[1] if rel else np.nan,
                       "S_vs_orig_hi": rel[2] if rel else np.nan, "S_vs_orig_p": rel[3] if rel else np.nan,
                       "p_U": u.pvalue, "r_rb": 2 * u.statistic / (len(a) * len(c)) - 1}
                if gb is not None and lv != "orig" and (sf, b, lv, "pg") in gb.index:
                    sb = ci(pd.concat([gb.loc[[(sf, b, lv, "pg")]], g.loc[[ck]]]), [(+1, pk), (-1, ck)])
                    row.update({"S_btree": sb[0], "S_btree_lo": sb[1], "S_btree_hi": sb[2],
                                "pg_btree_ms": 1000 * np.exp(gb.loc[(sf, b, lv, "pg"), "mean"])})
                if gc is not None and lv != "orig" and pk in gc.index and ck in gc.index:
                    row.update({"pg_read_MB_B": gc.loc[pk, "io_med"] / 1e6, "ch_read_MB_B": gc.loc[ck, "io_med"] / 1e6,
                                "S_B": float(np.exp(gc.loc[pk, "mean"] - gc.loc[ck, "mean"]))})
                rows.append(row)
    res = pd.DataFrame(rows)
    res["p_U_holm"] = holm(res["p_U"])

    out = [f"Selective queries, tag '{args.tag}' vs original (tag '{args.orig_tag}'), design D, warm, 8 GB",
           "S = PostgreSQL / ClickHouse (geometric means, 95% Welch t CI). S/orig < 1: gap shrinks when reading less.",
           "Read = median bytes read from storage per warm run.", ""]
    for sf, d in res.groupby("sf"):
        out.append(f"=== SF {sf}")
        out.append(f"{'query':<5} {'level':<9} {'PG ms':>9} {'CH ms':>8} {'PG MB':>8} {'CH MB':>7} "
                   f"{'S':>6} {'95% CI':>15} {'S/orig':>7} {'95% CI':>15}  {'Holm p (U)':>10}"
                   + ("   S_btree" if "S_btree" in res else ""))
        for _, r in d.iterrows():
            so = "" if np.isnan(r.S_vs_orig) else f"{r.S_vs_orig:7.2f} [{r.S_vs_orig_lo:5.2f},{r.S_vs_orig_hi:6.2f}]"
            bt = f"   {r.S_btree:6.2f}" if "S_btree" in res and not pd.isna(r.get("S_btree")) else ""
            out.append(f"{r.query:<5} {r.level:<9} {r.pg_ms:9.1f} {r.ch_ms:8.1f} {r.pg_read_MB:8.1f} {r.ch_read_MB:7.1f} "
                       f"{r.S:6.2f} [{r.S_lo:5.2f},{r.S_hi:6.2f}] {so:>23}  {r.p_U_holm:10.2g}{bt}")
        out.append("")
    if "S_B" in res:
        out.append("Control on design B (no skipping): median MB read per warm run, PG / CH, and S")
        for _, r in res.dropna(subset=["S_B"]).iterrows():
            out.append(f"  SF {r.sf} {r.query:<4} {r.level:<8} {r.pg_read_MB_B:8.1f} / {r.ch_read_MB_B:7.1f}   S_B = {r.S_B:.2f}")
    text = "\n".join(out)
    print(text)
    (RESULTS / "analysis_selective.txt").write_text(text + "\n")
    res.to_csv(RESULTS / "analysis_selective.csv", index=False)
    print("Saved results/analysis_selective.txt and .csv")


if __name__ == "__main__":
    main()
