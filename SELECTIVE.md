# Selective-query extension

## Goal

The main workload reads a large share of LINEITEM, the situation that favours a column store.
This extension asks: **how does the PostgreSQL / ClickHouse gap change when a query reads only a
small part of the data?** It adds selective variants of Q1, Q6, Q12 and Q14 by narrowing their
date range. It is an extension experiment: it does not replace the main hypotheses.

## Pre-declared plan (fixed before measuring)

| Item | Choice |
|---|---|
| Variants | `_m` one month, `_w` one week, `_d` one day (Q14 has no `_m`: its original range is already one month) |
| Ranges | Q1 and Q6 on `l_shipdate`, Q12 on `l_receiptdate` (+ implied `l_shipdate` bound), Q14 on `l_shipdate` |
| Design | **D** (LINEITEM sorted by ship date; ClickHouse sorting key, PostgreSQL BRIN), where a narrow filter really reads less |
| Sizes | SF 4 (both engines in memory) and SF 10 (PostgreSQL out of memory) |
| Runs | 3 warm-up + **30 warm runs** per variant, round-robin, idle host (no cold runs: run.py only does cold runs on design B) |
| Baseline | the original queries on design D, already measured in the `final` campaigns |
| Optional 1 | `selective_B`: same variants on design B, as a control (no skipping, so reads should not drop) |
| Optional 2 | `selective_btree`: PostgreSQL with an added B-tree on `d.lineitem(l_shipdate)` |

Expected direction (to be checked, not assumed):
- as the range narrows, both engines read less, fixed per-query costs weigh more, and **S decreases**;
- the memory-boundary jump seen at SF 10 should be **smaller** for selective variants, since little data is read;
- with a B-tree, PostgreSQL may **close the gap or win** on the one-day variants.

## Files

| File | Role |
|---|---|
| `scripts/make_selective.py` | Generates the 11 variants per engine from the existing `sql/<engine>/qN.sql` (only the date range changes) |
| `scripts/check_selective.py` | Validates the variants: PG = CH, design B = design D, at least one row |
| `scripts/analyze_selective.py` | Times, data read, S with 95% Welch CI, S(variant) / S(original), Mann-Whitney + Holm |
| `sql/postgres/btree_add.sql`, `btree_drop.sql` | Optional B-tree configuration |

## Steps

Copy the files into the repository (same folders), then from `~/DB-Benchmark` with the virtual environment active:

```bash
# 1. Generate the variants once (writes sql/postgres/q*_{m,w,d}.sql and sql/clickhouse/...)
python scripts/make_selective.py --dry-run     # look at the generated SQL first
python scripts/make_selective.py

Q="q1_m q1_w q1_d q6_m q6_w q6_d q12_m q12_w q12_d q14_w q14_d"
```

For **each SF (4, then 10)**, with that SF loaded (`bash scripts/load_test.sh <SF>` if needed):

```bash
SF=4
# 2. Validate (must print ALL CHECKS PASSED)
python scripts/check_selective.py --sf $SF

# 3. Main campaign: design D, both engines
python scripts/run.py --sf $SF --tag selective --designs D --queries $Q --rounds 30

# 4. (optional) control on design B, no cold runs
python scripts/run.py --sf $SF --tag selective_B --designs B --cold 0 --queries $Q --rounds 30

# 5. (optional) PostgreSQL with a B-tree on the ship date
docker compose up -d postgres && sleep 5
docker exec -i pg psql -U postgres < sql/postgres/btree_add.sql
python scripts/run.py --sf $SF --tag selective_btree --engines pg --designs D --queries $Q --rounds 30
docker compose up -d postgres && sleep 5
docker exec -i pg psql -U postgres < sql/postgres/btree_drop.sql
```

Then, once both sizes are done:

```bash
# 6. Analysis
python scripts/analyze_selective.py                       # main campaign only
python scripts/analyze_selective.py --btree-tag selective_btree --control-tag selective_B
```

Log each campaign in `results/CAMPAIGN_LOG.md` (date, SF, idle host, anything unusual), and commit the
generated SQL files together with the scripts.

## Notes

- Do not forget to **drop the B-tree** after step 5: otherwise PostgreSQL may use it in later design-D runs.
- The Q12 variants add `l_shipdate >= start - 30 days AND l_shipdate < end`. This is implied by the TPC-H
  rules (receipt date = ship date + 1 to 30 days; the query already requires ship < commit < receipt),
  so the result is unchanged (checked by `check_selective.py`). Without it, design D could not skip data
  for Q12, because it is sorted on the ship date, not the receipt date.
- If `make_selective.py` reports that it cannot find a date condition, the query file differs from the
  expected form: edit that variant by hand, keeping only the date range different.
