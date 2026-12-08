---
name: glinx-sqlite-performance
description: "Use when SQLite workloads scale badly or need tuning."
version: 1.2.0
author: Hermes Agent (SOPHiE v0.1.0; CD-002 additions)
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
7. **Schema additions must reach EXISTING databases.** A
   `if user_version < N: create_all` gate silently skips new
   tables/indexes for every DB already at or above N — new objects then
   exist only in fresh databases and the defect surfaces on first real
   use. Migrations must be keyed by SOURCE version and run incremental
   DDL (CREATE TABLE IF NOT EXISTS / ALTER) in place; the test suite
   must include a data-intact migration from a populated older-version
   file (version advanced, rows preserved, new objects present and
   empty), plus a reject-newer-version case. Smoke-test against a
   database built by the PREVIOUS release, never only fresh fixtures
   (SOPHiE schema v1→v2: passage_embedding was missing on every
   existing fabric until this test pattern was applied).
8. **Subprocess IPC: when transport dominates, batch operations through
   the IDENTICAL execution path.** Measure first: one SOPHiE CLI call
   cost 42.6 ms median regardless of op cost — process spawn is the
   budget. Add a batch endpoint (N ops in one process) where every op
   reuses the same allowlist + envelope function as the single-op path
   (never a second, lighter code path — a batch is not a side door),
   isolates per-call (a bad op becomes an error child at its index,
   rc=PARTIAL), and enforces count-match client-side (N requests, N
   child envelopes, or TransportError). Client validates every op/param
   BEFORE dispatch and every child envelope AFTER receipt, identically
   to single calls; on batch transport failure fall back to per-op and
   disclose it as a limitation. Coalesce only consecutive independent
   literal-arg steps (≤20/run). Count each op honestly in tool-call
   budgets. Measured (synthetic, DGX host): 11 subprocesses → 2 gave a
   full 10-citation answer 577 → 174 ms median (3.3x); 2-op plan −45%;
   61-question eval 14.2 → 7.9 s; verified-evidence outcome identical.
   Do not reach for persistent daemons or network services before
   batching removes the spawn floor.

## Known failure modes

- Quadratics invisible at unit-test scale (100-row fixtures).
- "It has an index" but the index is partial / expression / covering on
  different columns than the query shape.
- Optimizing CPU while fsync dominates, or vice versa.
- `UPDATE t SET updated_at=?` per call is fine by PK but turns each hot
  call into a write — acceptable only inside a batched transaction.
- Acceptance probes that MUTATE state (confirm/decide) legitimately fail
  on their second run against the same database (e.g. "candidate
  already decided", verified-count baseline +1). Before declaring a
  regression, check for prior-mutation evidence (decision/log rows);
  run mutating probes against freshly built fixtures only, and never
  weaken the assertion to make a rerun pass.

## Validation

Benchmarks at 3+ sizes with per-row cost reported; EXPLAIN-plan tests in
CI for each hot path; before/after numbers recorded in the release
(SOPHiE: 398s → 4.1s → 0.91s at 10k; 505s → 5.67s at 100k; CD-002 batch
transport: see procedure 8 numbers).

## CD-003 measured ladder (VERIFIED on aarch64, 1M-entity tier —
## glinx.ai commit 5df89e1, SOPHiE/scripts/bench_scale.py,
## reports/CD3-012_SCALE.md)

- Deterministic seeded load (entities + 3 facts + ~1 rel each + docs
  + FTS) at 10k/100k/1M: indexed point lookups are FLAT across 100x
  growth — 22 µs p95 at 1M entities (1.1 GB file, ~4.0M rows loaded at
  ~460k rows/s with executemany + periodic commits); FTS5 bm25 top-10
  0.44 ms p95 over 300k passages. B+tree paths do not degrade quietly;
  if they move, an index or plan regressed.
- **Deferred-index discipline:** the review-queue query
  (status='candidate' ORDER BY id LIMIT) is a full scan and scales
  linearly (0.39→4.0→57.7 ms). It stays under gate because it is
  human-opened, not per-request. Write the index lever
  ((enterprise_id,status,id)) and its write-amplification cost into
  the report BEFORE it becomes a problem — and only add it when a
  measured consumer needs it. The measurement precedes the claim; the
  claim precedes the index.
- Bench harness rules that keep numbers honest: fixed seed, refuse to
  overwrite the DB file (evidence discipline), hard caps on tier and
  iterations (bounded by construction), absolute ms ceilings for the
  host class (regression detectors, not marketing), gates re-baselined
  only by raising them with new measurements.

## Provenance / reference implementation

SOPHiE v0.1.0, /home/glinx-admin/Desktop/SOPHiE commit c255efd:
sophie/storage/db.py (ux_entity_key, ux_alias_active),
sophie/identity/resolution.py (predicate fix + comment),
tests/test_foundations.py IndexRegressionTests, scripts/bench_sophie.py.
CD-002 additions (proposals, repo mirror): canonical repo
/home/glinx-admin/Desktop/glinx.ai commits 1d95ae8 (schema v1→v2
migration + tests), 407d3bb (sophie batch / SophieAdapter.call_batch /
executor coalescing; SOPHiE tests/test_batch.py, EvA
tests/test_batch_transport.py). VERIFIED on this host (DGX Spark-class
aarch64, Python 3.14).
