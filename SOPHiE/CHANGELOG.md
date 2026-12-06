# Changelog — SOPHiE

## v0.1.0 (2026-12-05/06, synthetic development release)

Foundation release: end-to-end EDDiE→knowledge-fabric pipeline, stdlib +
SQLite only. Commits (oldest first):

- `20b6309` — s0–s3: scaffold; EDDiE contract v1
  (`schema/eddie_sophie_contract_v1.json`) validated against a fresh
  real EDDiE report on the synthetic corpus (partial-status semantics
  included); storage v1 schema (18 tables); extractors
  CSV/TSV/JSON/JSONL/SQLite(ro)/XLSX with full-record streaming.
- `2274f91` — SOP-003 normalization: config rules (ES/EN), Decimal
  money, date handling without timezone inference, unit split without
  conversion, ambiguous-locale refusal.
- `de79109` — SOP-004/005/006/009: ontology v1 + validator; canonical
  identity (namespaces, candidates-never-merge, reversible merges,
  enterprise isolation); two-pass evidence-backed relationship build;
  deterministic conflict resolution; snapshot-aware supersede/retract;
  atomic generations; mapping profile.
- `b3eb723` — SOP-010: allowlisted query API +
  `schema/sophie_tool_spec_v1.json`; envelope with provenance +
  limitations; bounded traversal; Decimal order totals; 6 business
  views vs independently computed ground truth.
- `040e413` — SOP-012: `sophie` CLI, exit codes 0/1/3/4/5/6
  subprocess-verified; folded normalize/connect refusal stubs; exact
  extraction accounting (observed = extracted + rejected + skipped +
  structural).
- `652a9a9` — SOP-011: sensitive-value scrubbing at the persistence
  chokepoint; **cross-tenant disclosure fixed** (query layer now
  enterprise-scoped with no existence oracle); error_log enterprise
  column; `--max-file-mb` ceilings; corporate gate; gateway integration
  doc; leakage audit with planted secrets.
- `7b1f463` — SOP-013/014: fabric report; self-contained deterministic
  SVG knowledge graph (candidate/verified visually distinct); 5
  business queries reconciled against raw-source ground truth
  (`scripts/business_queries_demo.py`).
- (this release) — documentation set; benchmarks
  (`scripts/bench_sophie.py`, 1k/10k/100k with P/R/F1); **performance:
  identity resolution was quadratic in two places — added unique index
  `ux_entity_key` on entity(enterprise_id, etype, canonical_key) and
  restored partial-index usability of `ux_alias_active` (alias SELECT
  now carries `decision='confirmed'`); 100k-tier build 505s → 5.7s
  (89×), linear scaling, P/R/F1 = 1.0 at every tier; acceptance report;
  verbatim reproduction run (fresh workspace: validate 0, build 4,
  business queries 0, report/graph 0, corporate gate 5, interrupt 6,
  fabric queryable post-interrupt); capability-acquisition protocol
  executed — new persistent skills `glinx-knowledge-fabric`,
  `glinx-sqlite-performance`; improved
  `glinx-sensitive-data-protection`, `glinx-benchmark-accuracy`;
  registry: `reports/GLINX_CAPABILITY_ACQUISITION.md`.

Known limitations: see SECURITY.md and the acceptance report. Synthetic
grade only; corporate pilot and production are NO-GO.
