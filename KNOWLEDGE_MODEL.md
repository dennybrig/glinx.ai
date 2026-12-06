# SOPHiE knowledge model (v0.1.0)

Physical: SQLite (`sophie/storage/db.py`). Logical separation: consumers
use `sophie/query/api.py`; nothing outside the storage module issues SQL
writes. Graph semantics are relational tables (`entity` nodes,
`relationship` edges) by design — no graph DB is required for v0.1.0.

## Core tables

- `enterprise` — tenant root. Everything else carries `enterprise_id`.
- `source` / `source_snapshot(kind full|partial)` / `dataset(rel_path,
  sha256, status)` — where knowledge came from; `kind` drives snapshot
  semantics (absence in a partial export never means deletion; absence in
  a FULL snapshot supersedes/retracts).
- `ingestion_run` / `stage_run` / `coverage(observed, rejected,
  structural, reasons_json)` — process truth. Invariant:
  `observed = extracted + rejected + skipped + structural` per dataset.
- `extracted_record(row_hash, status)` — raw record ledger enabling
  change detection and idempotence.
- `entity(etype, display_name, merged_into)` — canonical entities.
  Canonical id = sha256(enterprise|etype|namespace|source identifier).
- `entity_alias` — immutable observations binding source identifiers to
  entities within a namespace/system.
- `entity_candidate` — evidence-insufficient identity candidates, open or
  rejected. NEVER merged automatically; reads follow `merged_into`.
- `fact(entity_id, attr, value_json, value_type, unit, currency,
  transform, value_status, supersedes_id, provenance_id, effective_from/
  to, observed_at, generation, acl)` — the versioned assertion ledger.
- `relationship(rel_type, src_entity, dst_entity, status verified|
  candidate, method, evidence_id, dataset_ref, record_ref, acl)` — edges
  that cite the record that proves them.
- `evidence(dataset_id, rel_path, sheet, record_no, locator,
  content_sha256, extraction_version, normalization_rule, method,
  observed_at, quality, authorization, detail_json)` — the provenance
  chain target.
- `error_log(enterprise_id, error_type, rel_path, record_no, message)` —
  reference_gap / fact_conflict / extraction events.
- `knowledge_generation(status)` — atomic publication pointer: a
  generation is `committed` or abandoned; readers only see the committed
  generation.

## Fact lifecycle

first observation → `current`. Changed value (same entity+attr) → new row
`current`, old row `superseded` (pointed via `supersedes_id`), both kept.
Authoritative FULL snapshot no longer containing the record → `retracted`.
Conflicting simultaneous assertions → winner = first usable assertion in
source order; the disagreement is logged as `fact_conflict` (never
silently reconciled).

## Time model (bitemporal-ready)

`observed_at` (when SOPHiE learned), `effective_from/to` (when true in the
business world; UNKNOWN preserved as NULL), `generation` (knowledge
revision). Full bitemporal query surface is deferred; the columns and
semantics are already stored.

## Provenance rule

Every current fact and every verified relationship resolves through
`provenance_id`/`evidence_id` to (dataset, rel_path, record_no, content
hash, extraction version, normalization rule). Provenance coverage is
measured in benchmarks and the fabric report.
