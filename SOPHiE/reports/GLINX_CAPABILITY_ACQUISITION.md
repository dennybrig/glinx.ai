# GLINX Capability Acquisition — SOPHiE v0.1.0

**Date:** 2026-12-06 · **Protocol:** `glinx-capability-acquisition` v1.0.0
**Release HEAD:** see `git log` (post-release-commit id in CHANGELOG.md)

## 1. Skills reviewed (existing, loaded at kickoff & close)

`glinx-capability-acquisition`, `glinx-data-discovery-engine`,
`glinx-acceptance-testing`, `autonomous-project-build` — applied as-is,
still accurate.
`glinx-sensitive-data-protection`, `glinx-benchmark-accuracy` — improved
(§3). `glinx-restricted-execution-gateway`,
`glinx-secure-container-deployment` — reviewed; unchanged (SOPHiE added
no privileged infrastructure).

## 2. New skills created (2)

| skill | procedure | status |
|---|---|---|
| `glinx-knowledge-fabric` | evidence-backed knowledge fabric construction on SQLite: contract-first ingestion, accounting invariant, canonical identity + candidates-never-merge, two-pass joins with gap ledger (no invented entities), atomic generations, fact lifecycle & conflicts, provenance chain, allowlisted query surface, graph-honesty rules, independent ground-truth scoring | VERIFIED (106 tests + benchmarks on this host) |
| `glinx-sqlite-performance` | SQLite scaling discipline: tiered per-row-cost comparison, EXPLAIN-plan verification, partial-index predicate implication (the 89× fix), scan-vs-fsync diagnosis, plan-regression guard tests | VERIFIED (quadratic found, fixed, guarded, re-measured) |

## 3. Skills improved (2)

- `glinx-sensitive-data-protection` — added: scrub-at-the-single-
  persistence-chokepoint (with pattern-specificity ordering and
  preserve-business-identifiers rule); no-existence-oracle cross-tenant
  read semantics; SOPHiE provenance references.
- `glinx-benchmark-accuracy` — added pitfalls: fixtures that cannot move
  a metric (0/1 readings measuring nothing); the 10×data/100×time
  quadratic signature check across tiers; EXPLAIN guard recommendation.

## 4. Executable capability registry (VERIFIED on this host)

All in `/home/glinx-admin/Desktop/SOPHiE`, v0.1.0, Python 3.11+ stdlib +
SQLite only, synthetic grade (corporate use NO-GO by policy). Commits:
20b6309 (contract/storage/extract) → 2274f91 (normalization) → de79109
(ontology/identity/relationships/incremental) → b3eb723 (query) →
040e413 (CLI) → 652a9a9 (security) → 7b1f463 (fabric+business demos) →
8844089 (docs + index) → c255efd (perf completion + bench) → release.

| capability | interface | security requirements | validation | limitations |
|---|---|---|---|---|
| EDDiE contract validator | `sophie/contracts/eddie_v1.py`; CLI `validate` | none | tests/test_foundations.py | contract v1 shapes |
| Full structured extraction | `sophie/ingestion/extractor.py`; CLI `ingest` | read-only, path jail, ceilings, scrub-at-persistence | accounting invariant tests; leakage audit | CSV/TSV/JSON/JSONL/SQLite/XLSX only |
| Normalization rules | `sophie/normalization/rules.py` + `schema/normalization_rules_v1.json` | refuses ambiguity | unit tests (Decimal, ES/EN) | no conversions without rules |
| Identity service | `sophie/identity/resolution.py` | enterprise-partitioned; no auto-merge | positive/negative/stability tests | exact+alias only (no similarity scoring) |
| Knowledge builder | `sophie/knowledge/builder.py`; CLI `build` | atomic generations | idempotence/rollback/supersede tests; 100k bench | single writer |
| Query API | `sophie/query/api.py` + `schema/sophie_tool_spec_v1.json` | allowlist, isolation, bounded, no SQL surface | 17+ tests vs independent GT; injection probes | predefined views |
| Sensitive-value policy | `sophie/security/policy.py` | persistence chokepoint mandatory | planted-secret whole-file audit | pattern floor, not DLP |
| Corporate gate | `sophie/security/mode.py` | env + pilot file (marker/mode/owner) | fail-closed tests | issuance is human process |
| CLI | `bin/sophie` | exit codes carry truth (0/1/3/4/5/6) | subprocess tests | normalize/connect folded into build (documented) |
| Business-query harness | `scripts/business_queries_demo.py` | read-only sources | exits 0 iff all reconcile | SYN-MR expectations |
| Benchmark harness | `scripts/bench_sophie.py` | fixed seed; public CLI | P/R/F1=1.0 all tiers; 0 invented entities | synthetic; not enterprise-scale proof |
| Graph renderer | `sophie/reports/graph_html.py`; CLI `graph` | self-contained, honest display | well-formedness/determinism/candidate-distinctness | bounded node budget |

## 5. Honest capability gaps (not concealed)

- OS-enforced isolation still absent → synthetic-only posture inherited
  from EDDiE; pilot requires admin boundary + signed authorization.
- Entity resolution has no similarity scoring (by design in v0.1.0).
- ACLs propagated, not enforced. Bitemporal columns stored, query
  surface deferred. PDF/OCR/email/embeddings deferred (ROADMAP.md).
- Scrubber false negatives for unseen secret formats remain possible.

## 6. Fresh-session invocation

Skills load by name via `skill_view`; SOPHiE project docs
(`README.md`, `ARCHITECTURE.md`, `PROGRESS.md`) orient a new session;
close-out hook: "On completion, execute the glinx-capability-acquisition
skill before the final report."

## 7. Security constraints honored

No secrets/keys/transcripts in skills or registry (paths + commit ids
only); no privilege/host/Hermes-core changes; EDDiE repos and preserved
evidence untouched; security-sensitive capabilities explicitly marked
awaiting human review before operational trust.
