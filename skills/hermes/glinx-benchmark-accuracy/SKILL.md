---
name: glinx-benchmark-accuracy
description: "Use when benchmarks must measure accuracy, not just counts."
version: 1.0.0
author: Hermes Agent (EDDiE v0.1.3 EDD-035)
license: MIT
metadata:
  hermes:
    tags: [glinx, benchmark, precision, recall, ground-truth, performance]
    related_skills: [glinx-data-discovery-engine, glinx-acceptance-testing]
---

# Ground-Truth-Scored Benchmarking

## When to Use

Benchmarks for analytical tools (relationship inference, matching,
classification, detection) where reporting "N results in T seconds" hides
whether the results are CORRECT. Pattern verified in EDDiE v0.1.3
(EDD-035): counts-only benchmarks replaced by precision/recall against
fixture ground truth.

## Core procedures

1. **Embed ground truth in synthetic fixtures.** Generate the corpus so the
   true positives are derivable by construction (pairs sharing a unique
   marker value = identifier truth; same-family column sets = structural
   truth). Derive truth programmatically, never by hand-count.
2. **Design explicit non-truth.** Include high-frequency "hot" value
   combinations that naive algorithms return but truth excludes; expect and
   assert their suppression (measures false-positive resistance).
3. **Score honestly at every size.** tp/fp/fn → precision/recall/F1,
   per-basis and overall (union of bases for overall; per-basis kept as
   diagnostics). Record `exact_pair_match_claimed: False` — matching
   expected pair COUNTS is not correct identification.
4. **Coverage vs budget, always separate flags.** `coverage_complete`,
   `budget_limited_execution`, which budgets fired
   (`max_relationships`, `max_candidate_pairs(...)`). Recall denominator is
   ALWAYS the full truth set — even when the budget truncated candidates.
   Budget exhaustion is reported AS recall loss, never by shrinking the
   expectation.
5. **Measure runtime and peak RSS per run** (time.perf_counter +
   resource.getrusage(RUSAGE_SELF).ru_maxrss); publish the table.
6. **Determinism:** fixed seed, versioned fixture generator, release id in
   the output JSON; commit the results file so numbers are traceable to a
   commit.

## Reading the numbers (EDDiE example, synthetic)

Precision 1.0 at n=100/1k/10k (zero false positives at every size), recall
1.0 / 0.444 / 0.044 as budgets bind — the honest story: truncation drops
lowest-score pairs, so precision survives and recall is the constrained
axis. A counts-only benchmark would have "passed" while concealing 95%
missed relationships at n=10k.

## Known failure modes

- Expected value EXACTLY k times actual (k=2,3…) on dedup-sensitive
  measures → ground-truth builder double-counts duplicate source
  copies while the system content-dedupes (a corpus ships an
  `obsoletos/` shadow copy). Fix GT to apply the same dedup rule and
  verify against an anchor having both a header total and line sums;
  never "fix" the system toward a 2x oracle. (EvA v0.1.0, 2026-12-06)

- A metric silently reading 0 or 1 because the FIXTURE cannot produce any
  other value (SOPHiE: benchmark corpora mapped no attributes → 0 facts →
  "provenance_coverage: 0" looked like a product defect; the harness
  measured nothing). Before trusting a metric, verify the fixture can
  make it move in both directions.
- Performance tiers that smuggle a quadratic: compare per-row cost across
  tiers, not just totals (10k@4s and 100k@400s is quadratic — the 100x
  data / 100x time signature). Fix, re-run ALL tiers, and add an
  EXPLAIN QUERY PLAN guard test for every hot lookup. To localize the
  quadratic, cProfile the internal pipeline functions IN-PROCESS —
  profiling the subprocess wrapper shows only the parent's poll/select;
  the hot path is usually a per-record SELECT missing a composite index
  on exactly its WHERE columns.

- Benchmark "passing" on expected-count equality while identifying the
  wrong pairs.
- Truth sets that leak into features (ubiquitous columns create fake
  structural truth — exclude them).
- Reporting recall against the returned-candidate subset instead of full
  truth.
- Forgetting budget-limited runs are partial → comparing them to complete
  runs in trend tables.

## Validation

Self-check: on the n=100 tier (no budget fired) the tool must score
P=R=1.0 against truth — a benchmark that cannot achieve perfect scores on
an un-budgeted tier is broken or the truth definition is wrong.

## Provenance / reference implementation

EDDiE v0.1.3, commit 60dc840: scripts/bench_relationships.py
(`attach_synthetic_analysis` truth, `_prf`, `score_relationships`),
reports/bench_relationships_v013.json. SOPHiE v0.1.0 pipeline benchmark
(1k/10k/100k records, exact identifier-pair P/R, invented-entity
suppression, extraction+provenance coverage, RSS via RUSAGE_CHILDREN):
/home/glinx-admin/Desktop/SOPHiE scripts/bench_sophie.py,
reports/bench_sophie_v010.json (commit c255efd). VERIFIED.
