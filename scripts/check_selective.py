#!/usr/bin/env python3
"""Validate the selective query variants before timing them.

For the scale factor currently loaded, runs every variant on both engines and
both designs, one engine at a time (as in run.py), and checks that:
  * PostgreSQL and ClickHouse return the same result (same rows; numbers equal
    within a relative tolerance of 1e-6),
  * design B and design D return the same result (the extra Q12 shipdate bound
    and the physical order must not change anything),
  * each variant returns at least one row (a range with no data would be useless).

Usage (project root, virtual environment active):
  python scripts/check_selective.py --sf 4
  python scripts/check_selective.py --sf 4 --queries q6_w q6_d
Writes results/check_selective_sf<SF>.txt; exit code 1 if any check fails.
"""
import argparse
import decimal
import math
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import run  # noqa: E402  (reuses the connection and container helpers of run.py)

DEFAULT = ["q1_m", "q1_w", "q1_d", "q6_m", "q6_w", "q6_d",
           "q12_m", "q12_w", "q12_d", "q14_w", "q14_d"]
TOL = 1e-6


def norm(v):
    if isinstance(v, (int, float, decimal.Decimal)) and not isinstance(v, bool):
        return float(v)
    return str(v).strip()


def same(a, b):
    if len(a) != len(b):
        return False, f"{len(a)} vs {len(b)} rows"
    for i, (ra, rb) in enumerate(zip(a, b)):
        if len(ra) != len(rb):
            return False, f"row {i}: {len(ra)} vs {len(rb)} columns"
        for j, (x, y) in enumerate(zip(ra, rb)):
            x, y = norm(x), norm(y)
            if isinstance(x, float) and isinstance(y, float):
                if not math.isclose(x, y, rel_tol=TOL, abs_tol=1e-9):
                    return False, f"row {i} col {j}: {x!r} vs {y!r}"
            elif x != y:
                return False, f"row {i} col {j}: {x!r} vs {y!r}"
    return True, ""


def collect(engine, queries, designs, compose_files):
    other = "ch" if engine == "pg" else "pg"
    run.sh(["docker", "stop", run.CONTAINER[other]], check=False)
    run.compose(["up", "-d", run.SERVICE[engine]], compose_files)
    out = {}
    for design in designs:
        conn = run.connect(engine, design)
        for q in queries:
            out[(design, q)] = [tuple(r) for r in conn.run(run.load_sql(engine, q))]
        conn.close()
    run.compose(["stop", run.SERVICE[engine]], compose_files)
    return out


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--sf", type=int, required=True, help="scale factor currently loaded (for the log name)")
    ap.add_argument("--queries", nargs="+", default=DEFAULT)
    ap.add_argument("--designs", nargs="+", default=["B", "D"], choices=["B", "D"])
    ap.add_argument("--compose-file", action="append", default=None)
    args = ap.parse_args()
    files = args.compose_file or ["docker-compose.yml"]

    res = {e: collect(e, args.queries, args.designs, files) for e in ["pg", "ch"]}

    lines, ok_all = [f"Selective variants, SF {args.sf}, designs {args.designs}, tolerance {TOL}", ""], True
    lines.append(f"{'query':<7} {'rows':>5}  {'PG = CH':<10} {'B = D':<10} note")
    for q in args.queries:
        notes, checks = [], []
        for d in args.designs:
            good, why = same(res["pg"][(d, q)], res["ch"][(d, q)])
            checks.append(good)
            if not good:
                notes.append(f"{d}: {why}")
        engines_ok = all(checks)
        designs_ok = True
        if len(args.designs) == 2:
            for e in ["pg", "ch"]:
                good, why = same(res[e][("B", q)], res[e][("D", q)])
                if not good:
                    designs_ok = False
                    notes.append(f"{e} B vs D: {why}")
        nrows = len(res["pg"][(args.designs[-1], q)])
        if nrows == 0:
            notes.append("returns no rows")
        ok = engines_ok and designs_ok and nrows > 0
        ok_all &= ok
        lines.append(f"{q:<7} {nrows:>5}  {'ok' if engines_ok else 'MISMATCH':<10} "
                     f"{'ok' if designs_ok else 'MISMATCH':<10} {'; '.join(notes)}")
        lines.append(f"        PG: {res['pg'][(args.designs[-1], q)][:2]}")
    lines += ["", "ALL CHECKS PASSED" if ok_all else "SOME CHECKS FAILED: do not time these variants yet"]
    text = "\n".join(lines)
    print(text)
    run.RESULTS.mkdir(exist_ok=True)
    (run.RESULTS / f"check_selective_sf{args.sf}.txt").write_text(text + "\n")
    sys.exit(0 if ok_all else 1)


if __name__ == "__main__":
    main()
