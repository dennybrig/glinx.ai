# SOPHiE v0.1.0 architecture

## Position in GLINX

```
EDDiE (discovery) --report v1--> SOPHiE (knowledge fabric) --tool spec--> EvA (analyst)
```

SOPHiE depends on no LLM, no embedding model, no external service. Its
runtime is Python stdlib + SQLite. The EDDiE coupling is a *documented
JSON contract* (`schema/eddie_sophie_contract_v1.json`), never EDDiE's
private schema.

## Data flow

```
EDDiE report ─▶ contracts/eddie_v1.validate_report   (fail closed on shape)
             ─▶ ingestion/importer.snapshot_files    (corpus cross-check, sha256)
             ─▶ ingestion/extractor.run_extraction   (full records, streamed;
                extractors/: CSV/TSV/JSON/JSONL/SQLite(ro)/XLSX(read-only zip+xml))
                │   security/policy.scrub_value at the persistence chokepoint
                │   coverage accounting: observed = extracted+rejected+skipped+structural
             ─▶ normalization/rules (config-driven; Decimal money; ES/EN;
                 ambiguous locales REFUSED, never guessed; TZ never inferred)
             ─▶ knowledge/builder (one transaction, one generation):
                   identity: canonical id = sha256(enterprise|etype|namespace|source_id)
                             exact-alias matching; evidence-insufficient → CANDIDATE
                             rows, never merged
                   relationships: pass 1 entities, pass 2 joins from record-level
                             identifiers only; unresolved target → error_log
                             reference_gap (no invented entity)
                   facts: value_status current|superseded|retracted; conflicts
                             resolved first-usable-in-source-order, logged;
                             every fact carries provenance_id → evidence
             ─▶ knowledge_generation committed atomically (pointer flips;
                 fault → generation abandoned, previous intact)
             ─▶ query/api (allowlisted ops, enterprise-scoped, bounded)
             ─▶ reports/ (fabric report, self-contained deterministic SVG graph)
```

## Invariants

1. **Atomic generations.** A build is visible only when fully committed;
   injected faults (`SOPHIE_FAULT_AT`) leave the previous generation
   untouched (tested).
2. **Idempotence.** Rebuilding identical input yields zero new
   facts/entities (tested, 0-delta).
3. **No invention.** Missing join targets are `reference_gap` events; the
   fabric never grows an entity that no source named.
4. **Candidates ≠ knowledge.** Identity candidates are a separate table;
   verified views exclude them; the HTML graph draws them dashed red.
5. **Enterprise isolation.** Every read filters `enterprise_id`;
   cross-tenant lookups return `no_data` with no existence oracle.
6. **Scrub-at-persistence.** Sensitive values are removed before the first
   `INSERT`, so no downstream layer can leak them (whole-file byte audit
   in tests).
7. **Honest status.** Partial discovery, budgets and gaps propagate to
   exit code 4 and to every report; absence is `no_data` (exit 0), not an
   error.

## Storage (physical)

SQLite (WAL). Tables: `enterprise, source, source_snapshot, dataset,
ingestion_run, stage_run, coverage, error_log, extracted_record, entity,
entity_alias, entity_candidate, fact, relationship, evidence, ontology,
knowledge_generation, meta`. Graph-as-relations: nodes in `entity`, edges
in `relationship` with evidence references. Bitemporal-ready columns
(`effective_from/to`, `observed_at`, `generation`, `status`) exist now so
full bitemporality needs no redesign.

## Extension points (roadmap, not implemented)

- Storage adapters behind `storage/db.py` (PostgreSQL facts, Qdrant
  vectors, Neo4j graph) — the query API is the only sanctioned read path,
  so swapping engines does not touch consumers.
- `sophie/synchronization/` reserved for change-data-capture ingestion.
- Mapping profiles (`synthetic/mappings/*.json`) are data: new enterprise
  schemas are adopted by editing config, not code.

## Deliberate omissions (v0.1.0)

No PDF/OCR/email extraction, no embeddings/vector search, no NL query, no
live connectors, no multi-user ACL enforcement (ACL fields carried, not
enforced). See ROADMAP.md.
