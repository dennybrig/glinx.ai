# SOPHiE v0.1.0 — Acceptance Report
## Foundational Architecture and Enterprise Knowledge Fabric

**Date:** 2026-12-06 (CST) · **Project:** `/home/glinx-admin/Desktop/SOPHiE`
**Data posture:** 100% synthetic. No corporate information was accessed at
any point. All numbers below come from executed commands in this
environment; reproduction commands in §12.

---

## 1. Requirement-by-requirement results (SOP-001 … SOP-017)

| Req | Status | Evidence |
|---|---|---|
| SOP-001 EDDiE contract | **DONE** | `schema/eddie_sophie_contract_v1.json` + validator; validated against a real fresh EDDiE v0.1.3 report on the synthetic corpus; partial-status propagation; negative fixtures tested; evidence classes distinguished; candidates never promoted (hard rules tested) |
| SOP-002 full extraction | **DONE** | CSV/TSV/JSON/JSONL/SQLite(ro)/XLSX; full-record streaming; per-dataset accounting `observed = extracted + rejected + skipped + structural`; coverage exceeds EDDiE bounded samples (tested); unsupported formats reported |
| SOP-003 normalization | **DONE** | config rules ES/EN; Decimal money; dates w/o TZ inference; ambiguous locale REFUSED; provenance of transforms kept |
| SOP-004 ontology | **DONE** | `schema/glinx_enterprise_ontology_v1.json`: 24 entity types, 19 relationship types, invariants; loader validation; extensions via separate profiles |
| SOP-005 canonical identity | **DONE** | namespaced canonical keys; aliases; candidates never auto-merge; reversible merges; enterprise isolation; stability tested (0-delta rebuild) |
| SOP-006 evidence-backed relationships | **DONE** | record-identifier evidence only; unresolved → recorded gaps, no invented entities (0 invented in benchmarks and tests); similar-column unrelated datasets tested (0 false joins) |
| SOP-007 persistent knowledge model | **DONE** | SQLite, 18 tables, transactional, indexed (incl. `ux_entity_key`), versioned; logical/physical separation via query API |
| SOP-008 provenance & temporal | **DONE** | full evidence chain; learned vs effective time (unknown preserved as NULL); current/superseded/retracted; static-export disclaimer on every response |
| SOP-009 incremental consistency | **DONE** | idempotent rebuild (0-delta); change→supersede; full-snapshot absence→retract; partial absence≠deletion; atomic generations; injected-fault rollback tested |
| SOP-010 retrieval | **DONE** | `schema/sophie_tool_spec_v1.json`, 14 allowlisted ops, bounded traversal, JSON envelopes, no SQL surface; distinctions incl. conflicts and gaps |
| SOP-011 information protection | **DONE** | scrub-at-persistence (5 secret classes, whole-file leakage audit); business identifiers preserved; corporate mode fails closed (exit 5); enterprise isolation incl. cross-tenant oracle fix; sanitized errors; gateway docs. Pattern floor, NOT DLP (documented) |
| SOP-012 CLI | **DONE** | `sophie` with 12+ commands; exit codes 0/1/3/4/5/6 subprocess-verified; human+JSON; limits; interruption |
| SOP-013 fabric demo | **DONE** | 1804 entities / 5925 facts / 2202 verified relationships from the synthetic MR corpus; reports + self-contained deterministic SVG HTML graph; candidates visually distinct (dashed red); truncation + static-export disclosed |
| SOP-014 business queries | **DONE** | 5 predefined queries, all reconcile with ground truth computed independently from raw CSV/SQLite (`scripts/business_queries_demo.py`, exit 0) |
| SOP-015 regression suite | **DONE** | 104 unittest tests green; covers every listed area (see PROGRESS.md checklist); independent-ground-truth principle enforced |
| SOP-016 performance | **DONE** | 1k/10k/100k benchmarks with accuracy + runtime + RSS (see §9); quadratic identity lookup found and fixed |
| SOP-017 roadmap | **DONE** | ROADMAP.md: implemented/partial/proposed/deferred; nothing built merely to populate it |

## 2. Architecture (summary)

See `ARCHITECTURE.md`. EDDiE report → contract validation → snapshot
import (sha256 cross-check) → full extraction (scrub at persistence) →
config normalization → generation-atomic knowledge build (identity,
evidence-backed relationships, versioned facts with provenance) →
allowlisted query API → reports/graph. Stdlib + SQLite only; no GPU; no
network; no LLM.

## 3. EDDiE integration contract verification

- Contract validated against the actual fresh EDDiE v0.1.3 report
  (`synthetic/eddie_discovery/eddie_report_corpus.json`): PASS (exit 0).
- Corpus/report mismatch → refused at import (tested).
- Partial discovery (3 unresolved inspection errors in the source scan)
  → builds complete but exit 4 with coverage limitations everywhere:
  exercised in every fabric build.

## 4. Synthetic corpus

EDDiE's synthetic MR corpus (fresh authorized copy; original untouched):
CSV/TSV/JSON/JSONL/SQLite/XLSX structured business data (customers,
suppliers, products, sales orders, POs, invoices, inventory, production,
quality) + deliberately corrupt/unsupported material (corrupt supplier
ids, duplicate copies, mbox/pdf/png/docx/binary).

## 5. Extraction metrics (fabric build, SYN-MR)

| metric | value |
|---|---|
| Datasets discovered | 59 files / 13 tabular mapped + 1 deferred (dedup copy) |
| Records observed / extracted | 2614 / 2593 (+20 structural headers, 1 rejected — corrupt fixture, accounted) |
| Extraction coverage | 2593/2594 non-structural = 99.96% (the rejected row is a corrupt fixture row, recorded with reason) |
| Extraction status | partial — honest (source discovery was partial; carried through) |

## 6. Knowledge metrics

| metric | value |
|---|---|
| Canonical entities | 1804 (Customer 10+CRM dupes, Supplier 8, Product 12, SalesOrder 260, lines, POs, invoices, inventory, MO/lots/inspections/NCs, warehouses…) |
| Current facts | 5925 (provenance coverage 100%) |
| Verified relationships | 2202 (each cites record evidence) |
| Candidate relationships | 0 open identity candidates on this corpus (candidates shown dashed-red when present; mechanism tested) |
| Reference gaps | 680 (180 corrupt-CSV supplier refs + 500 orphan movement→OC refs) — recorded, never invented around |
| Conflicting facts | 40 (first-usable-wins + recorded) |
| Idempotence | rebuild 0-delta (tested) |
| Rollback | injected fault → generation abandoned, prior intact (tested) |

## 7. Business-query demonstrations

`scripts/business_queries_demo.py` — every expectation recomputed
directly from raw sources:

| query | result |
|---|---|
| Q1 customer SYN-CLI-1000 orders | 29 orders — reconcile (29 raw) |
| Q2 Decimal order totals | exact match on sampled orders incl. 306800.0, 4992.0 |
| Q3 order→invoice trace | 130/130 identifier-evidenced traces |
| Q4 supplier 500 POs | 5 (erp_core) + CSV corrupt-id gap story kept honest (0 fuzzy joins) |
| Q5 unresolved references | 680 gaps ≥ independent orphan counts (61 corrupt supplier ids, 499 orphan movement refs) |

All PASS; script exits 0 iff all reconcile.

## 8. Regression tests

`python3 -m unittest discover -s tests` → **Ran 104 tests … OK** (0
failures, 0 skips).

## 9. Performance benchmarks (SOP-016)

| tier | build (s) | child peak RSS Δ (MB) | precision | recall | extraction coverage | provenance coverage | invented entities |
|---:|---:|---:|---:|---:|---:|---:|---:|
| 1,000 | 0.553 | 8.6 | 1.0 | 1.0 | 1.0 | 1.0 | 0 |
| 10,000 | 0.912 | 27.5 | 1.0 | 1.0 | 1.0 | 1.0 | 0 |
| 100,000 | 5.667 | 263.1 | 1.0 | 1.0 | 1.0 | 1.0 | 0 |

Methodology: public CLI via subprocess, fresh workspace per tier, fixed
seed generator `bench_gen/1.0`; ground truth = identifier truth from the
generation structure; exact pair matching; 10% of orders reference
missing customers (must yield 0 edges, 0 invented entities — held at
every tier). Hardware: NVIDIA DGX Spark (aarch64), Python 3.14, SQLite
WAL, single process, CPU only (no GPU). Findings: identity resolution was quadratic in TWO places —
(1) missing `ux_entity_key` index on entity(enterprise_id, etype,
canonical_key) and (2) an alias SELECT lacking `decision='confirmed'`,
which prevented SQLite from using the partial unique index
`ux_alias_active` (full table scan per record). Before fixes: 100k tier
505s; after: 5.7s (89x), scaling 10x-data -> 6.2x-time (see table).
Machine-readable results: `reports/bench_sophie_v010.json`. No extrapolations beyond
the measured tiers.

## 10. Security verification

- Corporate gate fails closed without authorization file (exit 5,
  tested); no environment-variable-only bypass.
- Leakage audit: 5 planted secret classes absent from the entire SQLite
  file bytes and report artifacts; markers present (positive controls).
- Cross-tenant isolation: foreign identifiers → no_data, no existence
  oracle (regression test; defect found & fixed during hardening).
- Path traversal/symlink refusal tests; SQLite sources mode=ro; error
  envelopes sanitized (no tracebacks, bounded).
- NOT claimed: comprehensive DLP; OS-enforced isolation (absent — hence
  synthetic-only); ACL enforcement (fields carried only).

## 11. Known limitations & deferred capabilities

See `SECURITY.md` (residuals) and `ROADMAP.md` (proposed/deferred: PDF,
OCR, email, embeddings/vector/graph stores, CDC, connectors, metric
governance, multi-user auth, monitoring). Scrubbing patterns have false
negatives for unseen formats. Single-writer store.

## 12. Exact non-destructive reproduction commands

```sh
# all commands from the project root; synthetic-only; nothing outside the
# project or the scratch workspace is written; originals never modified
cd /home/glinx-admin/Desktop/SOPHiE
W=$(mktemp -d "$HOME/.hermes/cache/scratch/sophie_accept_XXXX")

# 1. contract validation of a real fresh EDDiE report          -> exit 0
./bin/sophie validate --report synthetic/eddie_discovery/eddie_report_corpus.json

# 2. full fabric build (exits 4: source discovery was PARTIAL — honest)
./bin/sophie build \
  --report synthetic/eddie_discovery/eddie_report_corpus.json \
  --corpus synthetic/corpus \
  --mapping synthetic/mappings/mr_mappings.json \
  --db "$W/fabric.db" --enterprise SYN-MR

# 3. business queries vs independent ground truth               -> exit 0
python3 scripts/business_queries_demo.py --db "$W/fabric.db" --out "$W"

# 4. fabric report + self-contained HTML graph                  -> exit 0
./bin/sophie report --db "$W/fabric.db" --out "$W/report"
./bin/sophie graph  --db "$W/fabric.db" --out "$W/graph.html"

# 5. regression suite                                          -> exit 0
python3 -m unittest discover -s tests

# 6. benchmarks 1k/10k/100k with accuracy                     -> exit 0
python3 scripts/bench_sophie.py --out "$W/bench.json"

# 7. corporate mode fails closed                               -> exit 5
SOPHIE_MODE=corporate ./bin/sophie capabilities; test $? -eq 5

# 8. interruption leaves previous generation intact            -> exit 6
SOPHIE_FAULT_AT=interrupt ./bin/sophie build --report synthetic/eddie_discovery/eddie_report_corpus.json \
  --corpus synthetic/corpus --db "$W/fabric.db" --enterprise SYN-MR; test $? -eq 6
```

## 13. Git commits

Git history: `git log --oneline` in the project (release HEAD recorded
in CHANGELOG.md; each SOP maps to one or more incremental commits).

## 14. Release decisions

| tier | decision | basis |
|---|---|---|
| 1. Synthetic development | **GO** | all 17 requirements DONE on synthetic data; 104 tests green; ground-truth reconciliations pass; evidence committed |
| 2. Controlled corporate-data pilot | **NO-GO** | OS-enforced isolation boundary NOT established on this host; human/admin pilot authorization not issued; ACL enforcement, DLP-depth and gateway transport unverified. Automated-test success is explicitly NOT evidence of pilot readiness |
| 3. Production deployment | **NO-GO** | all pilot blockers plus: single-node store, no multi-user auth, no operational monitoring, unproven at enterprise scale |

To revisit tier 2: an administrator must (a) establish and verify an
OS-enforced isolation boundary, (b) issue the signed pilot
authorization file per SECURITY.md, (c) review the security-sensitive
capabilities flagged in CAPABILITIES.md.

*Passing automated tests is not proof of production readiness.*
