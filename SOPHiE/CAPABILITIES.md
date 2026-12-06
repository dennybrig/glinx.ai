# SOPHiE capability registry (v0.1.0)

| capability | location | interface | deps | security requirements | validation | limitations |
|---|---|---|---|---|---|---|
| EDDiE contract validation | `sophie/contracts/eddie_v1.py` + `schema/eddie_sophie_contract_v1.json` | `validate_report(dict)`; CLI `validate` | stdlib | none (input is a report file) | tests/test_foundations.py + negative fixtures | v1 shape only |
| Full structured extraction | `sophie/ingestion/extractor.py`, `sophie/extractors/` | `run_extraction(store,...)`; CLI `ingest` | stdlib | read-only sources, path jail, size ceilings, scrub-at-persistence | per-dataset accounting invariant; >EDDiE-sample-size coverage tests | formats listed only; no PDF/OCR/email |
| Deterministic normalization | `sophie/normalization/rules.py` + `schema/normalization_rules_v1.json` | `normalize_value` | stdlib | none | 13+ unit tests incl. ambiguity refusals | ES/EN rulesets; no currency/unit conversion |
| Canonical identity + candidates | `sophie/identity/resolution.py` | `resolve_or_create`, candidates table | stdlib (sha256) | enterprise-partitioned; no auto-merge | positive/negative fixtures, stability tests | exact/alias matching only (no similarity scoring yet) |
| Evidence-backed relationships | `sophie/relationships/`, `sophie/knowledge/builder.py` | mapping-profile rules → `relationship` rows | stdlib | record-level evidence mandatory | ground-truth join tests incl. corrupt-id gap cases | rule-driven; schema similarity alone never links |
| Atomic knowledge generations | `sophie/knowledge/builder.py`, `sophie/storage/db.py` | `build(...)`; CLI `build` | SQLite | transactional; fault injection honored | idempotence + rollback + supersede/retract tests | single-writer |
| Allowlisted query API | `sophie/query/api.py` + `schema/sophie_tool_spec_v1.json` | 14 ops | stdlib | tenant isolation, bounded, no SQL surface | 17 tests vs independent GT; injection probes | predefined views; no ad-hoc aggregation DSL |
| Sensitive-value policy | `sophie/security/policy.py` | `scrub_value(v)` | stdlib | persistence chokepoint mandatory | planted-secret whole-file leakage audit | pattern floor, not DLP |
| Corporate gate | `sophie/security/mode.py` | `corporate_gate()` | stdlib | env + authorized pilot file (marker, mode, owner) | unit tests; fail-closed verified | pilot file issuance is a human process |
| Fabric reports + HTML graph | `sophie/reports/` | CLI `report`, `graph` | stdlib | self-contained output; honest candidate/truncation display | well-formedness, determinism, self-containment tests | bounded node budget |
| Business-query demo w/ independent GT | `scripts/business_queries_demo.py` | exit-0 iff all queries reconcile | stdlib | reads corpus read-only | 5/5 reconcile on SYN-MR corpus | corpus-specific expectations |
| Accuracy benchmarks | `scripts/bench_sophie.py` | tiers 1k/10k/100k → JSON | stdlib | fixed seed; public CLI only | P/R/F1=1.0, zero invented entities (see bench JSON) | synthetic; not enterprise-scale proof |

Version: v0.1.0. Git: see `git log` (release commit in CHANGELOG). All
capabilities synthetic-development grade; security-sensitive items require
human review before trusted operational use.
