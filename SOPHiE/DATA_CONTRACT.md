# EDDiE ↔ SOPHiE integration contract (v1)

Machine-readable definition: `schema/eddie_sophie_contract_v1.json`.
Validator: `sophie/contracts/eddie_v1.py` (`validate_report`,
`load_contract`, `load_snapshot`). CLI: `sophie validate --report FILE`.

## What SOPHiE consumes

The public EDDiE JSON report only (`{"report": {...}}`): identity
(`product`, `product_version` >= min), `scan.{scan_id,status,source_root}`,
`provenance.{inventory_scan_id,inventory_revision,analytical_generations,
unresolved_errors}`, `summary.{files,unique_contents,error_files}`,
`sections.*` (format_distribution required; spreadsheets/databases column
metadata, relationships candidates, sensitive flags, ingestion
recommendations used where present).

## Evidence classes (explicitly distinguished)

| class | meaning |
|---|---|
| authoritative | physical inventory facts (file count, hashes, sizes) |
| observation | EDDiE measurements (formats, columns, quality scores) |
| inference | EDDiE classifications (business category etc.) — advisory only |
| candidate | file-pair relationship candidates — exploration input only |
| validated | relationships SOPHiE established from record-level evidence |
| missing | explicit absence (not zero, not success) |

## Partial-completion semantics

`scan.status = partial` OR `provenance.unresolved_errors > 0` ⇒ the whole
downstream chain is marked partial: builds proceed but exit 4 and every
report carries the coverage limitation. Partial is never success.

## Hard rules (enforced, tested)

1. Candidate relationships are never promoted to trusted knowledge.
2. Inferred classifications are never stored as facts about reality.
3. The corpus copy must match the report's relative-path namespace
   (count + per-file sha256 cross-check at import).
4. EDDiE sensitive flags influence SOPHiE's sensitive-field policy.
5. SOPHiE never reads EDDiE's SQLite; only this document + the JSON.

## Known gaps / adapter notes

- The report embeds per-file column metadata for sampled files only;
  SOPHiE re-derives full schemas itself during extraction (SOP-002), so
  this is acceptable.
- If a future required field is absent, a contract proposal goes in
  `schema/` as a new version; EDDiE is never silently patched.

Fixtures: `synthetic/eddie_discovery/eddie_report_corpus.json` (real EDDiE
output on the synthetic corpus), plus negative fixtures in
`tests/test_foundations.py`.
