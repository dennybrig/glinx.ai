---
name: glinx-sqlite-performance
description: "Use when SQLite workloads scale badly or need tuning."
version: 1.0.0
author: Hermes Agent (SOPHiE v0.1.0)
license: MIT
metadata:
  hermes:
    tags: [sqlite, performance, index, explain-plan, scaling]
    related_skills: [glinx-benchmark-accuracy]
---

# SQLite Performance Discipline

## When to Use

Write-heavy SQLite workloads (ETL, knowledge builders) that must scale to
100k+ rows on stdlib — or when tiered benchmarks show a quadratic.

## Core procedures

1. **Compare per-row cost across size tiers, not totals.** 10x data with
   ~10x time = linear; with ~100x time = quadratic. Report both tiers in
   the same table so the signature is visible.
2. **Every hot lookup needs a matching index — and verify SQLite can USE
   it.** `EXPLAIN QUERY PLAN` must show the index, not `SCAN`. Two real
   culprits found by benchmarking SOPHiE v0.1.0 (100k build 505s → 5.7s,
   89x):
   - upsert-style `SELECT ... WHERE enterprise_id=? AND etype=? AND
     canonical_key=?` with no composite index → full scan per record.
     Fix: `CREATE UNIQUE INDEX ON t(a,b,c)`.
   - **Edge tables traversed both ways need an index leading EACH
     endpoint column.** A unique/covering index leading with `src`
     does not serve `WHERE enterprise_id=? AND dst_entity=?` (inbound
     traversal) — plan shows `SCAN`. Add the dst-leading companion
     `(a, dst, status)` and EXPLAIN both directions. Invisible at
     2k rows; at 150k edge rows the scan cost 2.2 s per 200 lookups
     vs 2 ms indexed (~1000x).
   - **Partial unique indexes require the query to IMPLY the index
     predicate.** `CREATE UNIQUE INDEX ... WHERE revoked_at IS NULL AND
     decision='confirmed'` is invisible to a SELECT that omits
     `decision='confirmed'` — it silently degrades to full scan per
     record. Adding the (semantically already-true) predicate restored
     index use. Audit EVERY partial index against its lookup queries.
3. **Guard plans with tests.** A unit test running `EXPLAIN QUERY PLAN`
   and asserting the index name appears catches regressions that feature
   tests never see (small fixtures make quadratics invisible).
4. **Distinguish scan-CPU from fsync-IO when ms/call grows.** journal_mode
   + synchronous settings make each COMMIT an fsync; a per-row cost of
   ~2-3 ms that vanishes inside one big transaction was IO, while cost
   proportional to table size was scan. Measure both: same-table loop
   inside one transaction vs per-statement commit.
5. **Batch + transaction shape:** one transaction per logical unit (the
   atomic publication doubles as the perf win); bulk INSERT via
   executemany; indexes created before the data they serve (schema time),
   not after first scan.
6. **Profile before optimizing:** cProfile the in-process pipeline
   (subprocess profiles show only `select.poll`); then time the suspect
   function against a realistic-size DB — `resolve_or_create` at 40k rows
   localized both quadratics to ms/call values.

## Known failure modes

- Quadratics invisible at unit-test scale (100-row fixtures).
- "It has an index" but the index is partial / expression / covering on
  different columns than the query shape.
- Optimizing CPU while fsync dominates, or vice versa.
- `UPDATE t SET updated_at=?` per call is fine by PK but turns each hot
  call into a write — acceptable only inside a batched transaction.

## Validation

Benchmarks at 3+ sizes with per-row cost reported; EXPLAIN-plan tests in
CI for each hot path; before/after numbers recorded in the release
(SOPHiE: 398s → 4.1s → 0.91s at 10k; 505s → 5.67s at 100k).

## Provenance / reference implementation

SOPHiE v0.1.0, /home/glinx-admin/Desktop/SOPHiE commit c255efd:
sophie/storage/db.py (ux_entity_key, ux_alias_active),
sophie/identity/resolution.py (predicate fix + comment),
tests/test_foundations.py IndexRegressionTests, scripts/bench_sophie.py.
VERIFIED on this host (DGX Spark-class aarch64, Python 3.14).
