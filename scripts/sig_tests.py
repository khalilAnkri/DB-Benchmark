#!/usr/bin/env python3
"""Formal significance tests: PostgreSQL vs ClickHouse, per query and scale factor.

For each (query, SF) on design B, warm runs of the 'final' campaign:
  1. Normality check (Shapiro-Wilk) on each engine's run times, raw and log.
  2. Test choice:
       - both engines normal (on log times)  -> Welch's t-test on log times
       - otherwise                           -> Mann-Whitney U test on raw times
     Both tests are always reported; the 'chosen' column says which one applies.
  3. Effect size: ratio of geometric means (= speedup S) and rank-biserial
     correlation (+1 = every PostgreSQL run slower than every ClickHouse run).
  4. Holm-Bonferroni correction across all comparisons.

Why Mann-Whitney U and not Wilcoxon signed-rank: the signed-rank test needs
paired observations. Our PostgreSQL and ClickHouse runs are separate samples
(the engines run one after the other, never together), so run k of one engine
is not paired with run k of the other. Mann-Whitney U is the test for two
independent samples.

The same procedure is applied to the cold runs and to the 4 GB memory check.

Usage (project root, virtual environment active):
  python scripts/sig_tests.py
  python scripts/sig_tests.py --tag final --memcheck-tag memcheck
Outputs: results/sig_tests_<tag>.csv and .txt
"""
import argparse
from pathlib import Path

import numpy as np
import pandas as pd
from scipy import stats

ROOT = Path(__file__).resolve().parent.parent
RESULTS = ROOT / "results"
QUERIES = ["q1", "q6", "q12", "q14"]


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
    return df[(df["design"] == "B") & (df["seconds"] > 0)]


def shapiro_p(x):
    return stats.shapiro(x).pvalue if len(x) >= 3 else np.nan


def holm(pvals):
    """Holm-Bonferroni adjusted p-values."""
    p = np.asarray(pvals, float)
    order = np.argsort(p)
    m = len(p)
    adj = np.empty(m)
    running = 0.0
    for rank, i in enumerate(order):
        running = max(running, (m - rank) * p[i])
        adj[i] = min(1.0, running)
    return adj


def compare(pg, ch, alpha):
    lpg, lch = np.log(pg), np.log(ch)
    sw = {"sw_pg_raw": shapiro_p(pg), "sw_ch_raw": shapiro_p(ch),
          "sw_pg_log": shapiro_p(lpg), "sw_ch_log": shapiro_p(lch)}
    normal_log = sw["sw_pg_log"] > alpha and sw["sw_ch_log"] > alpha

    t = stats.ttest_ind(lpg, lch, equal_var=False, alternative="two-sided")
    u = stats.mannwhitneyu(pg, ch, alternative="two-sided", method="auto")
    n1, n2 = len(pg), len(ch)
    rank_biserial = 2 * u.statistic / (n1 * n2) - 1

    chosen = "welch_t_log" if normal_log else "mann_whitney_u"
    return {
        "n_pg": n1, "n_ch": n2,
        "median_pg_s": np.median(pg), "median_ch_s": np.median(ch),
        "S_median": np.median(pg) / np.median(ch),
        "S_geomean": float(np.exp(lpg.mean() - lch.mean())),
        **sw,
        "t_stat": t.statistic, "t_df": t.df, "p_t": t.pvalue,
        "U_stat": u.statistic, "p_U": u.pvalue,
        "rank_biserial": rank_biserial,
        "chosen": chosen,
        "p_chosen": t.pvalue if normal_log else u.pvalue,
    }


def run_block(df, label, alpha):
    rows = []
    for (q, sf), g in df.groupby(["query", "sf"]):
        pg = g.loc[g.engine == "pg", "seconds"].to_numpy()
        ch = g.loc[g.engine == "ch", "seconds"].to_numpy()
        if len(pg) < 3 or len(ch) < 3:
            continue
        rows.append({"block": label, "query": q, "sf": sf, **compare(pg, ch, alpha)})
    return rows


def main():
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--tag", default="final")
    ap.add_argument("--memcheck-tag", default="memcheck")
    ap.add_argument("--alpha", type=float, default=0.05)
    args = ap.parse_args()

    df = load()
    main_df = df[(df.tag == args.tag) & (df.mem == 8)]
    mem4 = df[(df.tag == args.memcheck_tag) & (df.mem == 4)]
    if main_df.empty:
        raise SystemExit(f"No design-B runs with tag '{args.tag}' and 8 GB in runs.csv")

    rows = (run_block(main_df[main_df.cache == "warm"], "warm 8GB", args.alpha)
            + run_block(main_df[main_df.cache == "cold"], "cold 8GB", args.alpha)
            + run_block(mem4[mem4.cache == "warm"], "warm 4GB", args.alpha))
    res = pd.DataFrame(rows)
    res["p_holm"] = holm(res["p_chosen"])
    res["significant"] = res["p_holm"] < args.alpha
    res["query"] = pd.Categorical(res["query"], QUERIES, ordered=True)
    res = res.sort_values(["block", "query", "sf"])

    lines = [f"Significance tests, tag '{args.tag}', design B, alpha = {args.alpha}, "
             f"Holm correction over {len(res)} comparisons", ""]
    for block, b in res.groupby("block", sort=False):
        lines.append(f"=== {block}")
        lines.append(f"{'query':<5} {'SF':>3} {'n':>7} {'S(med)':>7} {'S(geo)':>7} "
                     f"{'SW log pg/ch':>13} {'test':>15} {'p':>9} {'p_holm':>9} {'r_rb':>6}  sig")
        for _, r in b.iterrows():
            lines.append(
                f"{r['query']:<5} {r.sf:>3} {f'{r.n_pg}/{r.n_ch}':>7} {r.S_median:7.2f} "
                f"{r.S_geomean:7.2f} {r.sw_pg_log:6.2f}/{r.sw_ch_log:<6.2f} {r.chosen:>15} "
                f"{r.p_chosen:9.2g} {r.p_holm:9.2g} {r.rank_biserial:6.2f}  "
                f"{'yes' if r.significant else 'no'}")
        lines.append("")
    n_norm = int((res.chosen == "welch_t_log").sum())
    lines.append(f"Normal on log scale (both engines, Shapiro-Wilk p > {args.alpha}): "
                 f"{n_norm}/{len(res)} comparisons -> Welch t; others -> Mann-Whitney U.")
    lines.append("r_rb = rank-biserial correlation: +1 means every PostgreSQL run was slower "
                 "than every ClickHouse run.")
    text = "\n".join(lines)
    print(text)

    RESULTS.mkdir(exist_ok=True)
    res.to_csv(RESULTS / f"sig_tests_{args.tag}.csv", index=False)
    (RESULTS / f"sig_tests_{args.tag}.txt").write_text(text + "\n")
    print(f"\nSaved results/sig_tests_{args.tag}.csv and .txt")


if __name__ == "__main__":
    main()