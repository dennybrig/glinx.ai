# GLINX Continuous Development — PROGRESS

**Cycle:** CD-001 · started 2026-12-06 · canonical repo
`/home/glinx-admin/Desktop/glinx.ai` (baseline commit `4fba467`).
**Constraints:** local commits only — NO push, NO history rewrite, no
sudo, synthetic data only, corporate/production NO-GO.

## Status per milestone

- [x] CD-01 baseline verification + merge-integrity fixes + SOPHiE-BUG-001 fix
- [x] CD-02 record-level evidence traceability through EvA citations
- [x] CD-03 conflicting-information handling at record level
- [ ] CD-04 entity resolution & relationship accuracy pass
- [ ] CD-05 EvA analytical expansion (comparisons, time periods, grouped aggregations)
- [ ] CD-06 local LLM integration investigation (safe)
- [ ] CD-07 performance measurement + targeted optimization
- [ ] CD-08 docs, skill proposals, final report

## CD-01 details (committed this checkpoint)

Baseline pre-fix: SOPHiE 107?/FAIL, EDDiE 29F+11E+18s, EvA 100 OK.
Root causes found (all merge-integration defects, not code rot):
1. `.gitignore *.db` silently dropped corpus fixture
   `synthetic/corpus/_testing_adversarial/db_no_sqlite.db` → corpus/report
   count mismatch (58≠59) → SOPHiE query tests errored. Fixed: file
   restored + negation rule (note: gitignore has NO trailing comments —
   first attempt failed silently).
2. EDDiE `bin/eddie` demanded a project-local `.venv` (fresh clone →
   rc=3, 40 CLI failures). Fixed: python3 fallback.
3. EDDiE `synthetic/MR-sample` is generated (gitignored) and absent →
   repro tests failed. Fixed: `scripts/generate_synthetic.py` run +
   test harness hardcoded `.venv/bin/python` replaced with venv-or-
   sys.executable resolution.
4. SOPHiE launcher ignored its own resolved DIR → rc=127 from any
   foreign cwd. Fixed: PYTHONPATH export (no cd; caller-relative path
   semantics preserved).
5. SOPHiE-BUG-001 (bidirectional traverse ProgrammingError) root-caused
   at query/api.py `_edges()` (2 placeholders, 1 binding) and FIXED;
   regression test `test_traverse_both_regression_sophie_bug_001`
   (both == in∪out, no dups, depth 2). EvA now plans ONE 'both'
   traversal for entity_profile (was in+out two-step); contract quirk
   updated to FIXED status; workaround limitation text removed.
6. EvA entity_profile phrasing gap: "profile OF customer X" fell to
   unsupported → connector words handled; regression tests EN+ES +
   hijack guards.
7. EvA hardcoded absolute paths (Desktop/SOPHiE, Desktop/EDDiE) →
   canonical relative resolution (cli DEFAULT_SOPHIE_ROOT, tests,
   scripts).

Post-fix verification (canonical tree):
- SOPHiE: Ran 107 tests OK (incl. new regression).
- EDDiE: Ran 312 tests OK (skipped=18, documented upstream).
- EvA: Ran 102 tests OK (incl. new profile phrasing tests).
- Fresh canonical fabric: exact baselines (2593 extracted/1804/5925/
  2202/680/40, rc=4 PARTIAL as designed).
- EvA evaluate on canonical fabric: 53/53, 9/9 abstentions, 0 disclosures.
- Live profile answer via single 'both' traversal: answered, 5 verified
  evidence refs.

## CD-02 details

- SOPHiE views now emit per-row `evidence_ids` (fact.provenance_id +
  relationship.evidence_id): customer_orders (rel+total+date+line
  qty/line rels), product_inventory (of/at/qty), supplier_orders,
  order_invoice_trace, order_total (header+lines). Helper `_evid()`
  dedups/sorts.
- EvA `_harvest_row_evidence()` in _finalize: recursive harvest of
  evidence_ids from step results -> evidence_id-kind refs -> existing
  re-fetch verification (sampled<=5, disclosed).
- Verified live: anchor answer cites 10 row-level ids, all verified
  True; operation-level disclosure no longer fires for these answers.
- evaluate 53/53 / 9/9 / 0 unchanged; SOPHiE 108 OK (new
  test_view_rows_carry_record_level_evidence_ids); EvA 102 OK.
- Docs: EvA/TOOL_INTERFACE.md quirks updated (BUG-001 fixed status +
  row-level evidence).

## CD-03 details

- CRASH FIXED (latent, shipped in v0.1.0): EvA entity_profile crashed
  with AttributeError ('str' object has no attribute 'get') for any
  entity with conflicts — conflicting_facts were error-log message
  strings. Repro: profile of SYN-SUP-501.
- SOPHiE builder now RETAINS losing assertions as status='conflicted'
  fact rows with own provenance (both conflict sites: batch
  aggregation + same-generation _store_fact), idempotent on
  (entity,attr,gen,value). Current-fact counts unchanged
  (5925/1804/2202 exact); 46 conflict rows across 40 conflicted keys.
- get_entity returns structured conflicting_facts
  [{attr,value,evidence_id,generation,note}] with legacy message
  fallback; EvA renders both claims (winner in facts, competitor in
  conflicts) and cites the losing assertion's evidence id (re-verified).
- SQLite pitfall hit: INSERT..SELECT with a PARENTHESIZED select list =
  row value -> 'row value misused'; drop the parens.
- Tests: SOPHiE 109 OK (structured conflicts on SYN-SUP-501, evidence
  resolves), EvA 103 OK (profile-conflict regression). evaluate 53/53,
  9/9, 0 on cd03 fabric.

## Resume notes

- Fabric for manual probing: `~/.hermes/cache/scratch/cd01_*/fabric.db`
  (EVA_SOPHIE_DB). Rebuild command in acceptance §9 pattern.
- Next: CD-02 — SOPHiE views expose per-row evidence ids so EvA
  citations become row-level verifiable (currently operation-level with
  disclosed limitation in verify path).
