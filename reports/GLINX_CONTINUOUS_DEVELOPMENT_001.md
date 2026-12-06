# GLINX Continuous Development — Report 001

**Cycle:** CD-001
**Date:** 2026-12-06
**Canonical repo:** `/home/glinx-admin/Desktop/glinx.ai`
**Baseline commit:** `4fba467` ("Add persistent GLINX engineering skills acquired by HERMES") — the current GitHub checkpoint.
**Published state:** GitHub remains at `4fba467`. No push performed (mandatory publication restriction honored).

Tagline unchanged: EDDiE discovers. SOPHiE connects. EvA understands. The LLM is
replaceable; the enterprise knowledge fabric is the durable asset.

---

## 1. Development objectives

Per the continuous-development brief: reproduce prior acceptance, fix defects,
improve cross-engine integration, entity resolution and relationship accuracy,
record-level evidence and citation traceability, the known SOPHiE bidirectional
traversal issue, conflicting-information handling, EvA reasoning/analytics, safe
local-LLM integration, deterministic financial calculations, regression/integration
coverage, measurable performance, documentation, and capability acquisition.
Foundational correctness before architectural complexity.

---

## 2. Baseline verification (reproduced before changes)

Fresh preflight against the three preserved original engine repos:

| Engine | Suite | Result |
|---|---|---|
| SOPHiE | `unittest discover -s tests` | OK |
| EDDiE  | `unittest discover -s tests` | OK (skipped=18, documented upstream) |
| EvA    | two consecutive runs | Ran 100 tests OK; Ran 100 tests OK |

Fabric invariants re-established on the canonical corpus (SYN-MR) and treated as
must-not-move assertions: 2614 observed → 2593 extracted / 1 rejected / 20
structural; 1804 entities; **5925 current facts**; **2202 verified relationships**;
680 reference gaps; 40 conflicted keys.

---

## 3. Improvements implemented & defects corrected

### CD-01 — merge integrity + SOPHiE-BUG-001 (traversal)
- **Defect (test-blocking):** the adversarial fixture
  `SOPHiE/synthetic/corpus/_testing_adversarial/db_no_sqlite.db` was silently
  dropped at repo merge by a `*.db` ignore rule, breaking the corpus-vs-report
  file-count contract (`corpus file count 58 != report summary.files 59`).
  Restored the fixture; added a correct gitignore negation.
- **Defect (product, the brief's "bidirectional traversal issue"):** SOPHiE
  `query/api.py::_edges()` built two `?` placeholders for the entity id under the
  `direction='both'` OR clause but bound it once →
  `ProgrammingError: Incorrect number of bindings supplied (4 vs 3)`. Fixed to
  bind both placeholders. Regression test `test_traverse_both_regression_sophie_bug_001`
  (asserts `both` == set-union of `in`+`out`, no dups, depth>1, limit honored).
- **Cross-engine:** removed EvA's in+out two-step workaround; the planner now
  issues a single `sophie.traverse(direction='both')`. Contract quirk rewritten as
  FIXED with the original repro retained for release-build awareness.
- **Portability:** de-hardcoded all cross-engine paths to `parents[2]` siblings;
  EDDiE subprocess tests now fall back to `sys.executable` when `.venv` is absent
  (a stdlib-only project must not require a venv first).
- **Coverage gap:** profile phrasing "profile **of** customer X" fell through to
  `clarify`; broadened the entity_profile connector class.

### CD-02 — record-level evidence & citation traceability
- SOPHiE views now emit per-row `evidence_ids` (via `_evid()`: deduped, sorted,
  positive-int) across `view_customer_orders`, `view_product_inventory`,
  `view_supplier_orders`, `view_order_invoice_trace`, `view_order_total`.
- EvA `_harvest_row_evidence()` recursively collects those ids into re-verified
  `evidence_id` citations (deterministic sample ≤5, disclosed when sampled).
- Live: SYN-CLI-1000 anchor answer cites 10 row-level ids, all re-verified True;
  the operation-level-only disclosure no longer fires.

### CD-03 — conflicting-information handling (latent v0.1.0 crash fixed)
- **Defect (latent crash shipped in EvA v0.1.0):** `AttributeError: 'str' object
  has no attribute 'get'` in `entity_profile` for any entity with a fact conflict
  (never exercised because demoed customers had none). Repro: profile supplier
  SYN-SUP-501.
- **Fix (SOPHiE builder):** losing assertions of every conflict are now RETAINED
  as `status='conflicted'` fact rows carrying their own provenance, at both
  conflict sites (batch aggregation and same-generation `_store_fact`), idempotent
  per (entity, attr, generation, value). `get_entity` returns structured
  `conflicting_facts {attr, value, evidence_id, generation, note}` with a
  legacy-message fallback.
- EvA shows the winning claim in facts, the competitor in `conflicts`, and cites
  the losing assertion's evidence id (re-verified). +46 retained conflicting rows
  across the 40 conflicted keys; core metrics unchanged.

### CD-04 — relationship accuracy (dirty identifiers → candidates)
- Probe: 180 Supplier reference_gaps carry corrupt ids `SYN-SUP-5NN-K`; **61/61**
  distinct ids resolve to a real supplier alias after stripping the trailing `-N`;
  PurchaseOrder gaps (`SYN-OC-…`, `SYN-RV-…`) match nothing and stay gaps.
- **Never auto-join a corrupt id.** Connect now emits **candidate** relationships
  for suffix near-matches (status='candidate',
  method='dirty_id_suffix_near_match', score 0.75, real evidence/record
  provenance); 177 created. Confirmation stays an explicit identity decision; the
  reference_gap stays logged. A later record-level identifier match UPGRADES a
  candidate to verified (3 observed), never the reverse.
- Candidates surface only via `traverse(include_candidates=True)` / graph — never
  in strict business views. Verified baseline unchanged at 2202.

### CD financial-calc hardening (deterministic)
- `sum_order_totals` now discloses when orders carry no `sales_order_no`/`id`:
  such rows cannot be deduplicated and would inflate the total. The inflation risk
  is stated as an explicit limitation rather than summed silently. Decimal-only
  math, currency discipline and dedup-by-`sales_order_no` were already present and
  are regression-tested.

### CD-07 — performance (measured, not guessed)
- Baseline: `view_customer_orders` ~6 ms/call (29 orders) — the views are not the
  bottleneck; SOPHiE subprocess transport (~100 ms/call) dominates end-to-end.
- **Real defect found via `EXPLAIN QUERY PLAN`:** inbound traversals
  (`dst_entity=?`) and the business views **full-scanned** `relationship` (the
  only relevant index, `ux_rel_active`, leads with `src_entity`).
- Added `ix_rel_dst(enterprise_id,dst_entity,status)` and
  `ix_rel_src(enterprise_id,src_entity,status)` to schema DDL (`IF NOT EXISTS` →
  applies to existing fabrics on reopen).
- **Measured at 152k relationship rows:** 200 inbound lookups 2169 ms → **2 ms**
  (plan `SCAN r` → `SEARCH … USING COVERING INDEX ix_rel_dst`). Invisible at
  2.2k rows, pathological at enterprise scale before the fix.

### Local-LLM integration (investigated, bounded)
- The OpenAI-compatible local adapter (`eva/model/qwen_local.py`) is
  environment-only-configured, validates model output against the intent
  vocabulary before planning, and treats model/conversation content strictly as
  untrusted DATA. It remains tested **only against a stub HTTP server**.
- **EVA-B1 (unchanged, not bypassed):** the deployment endpoint requires an API
  key; accessing existing credentials is prohibited, so no live-LLM demonstration
  is produced and no cloud LLM is invoked.

---

## 4. Git commits (this cycle; local only)

| Commit | Summary |
|---|---|
| `5c20649` | CD-01 baseline verification + merge-integrity fixes + SOPHiE-BUG-001 fixed |
| `84691fe` | CD-02 record-level evidence traceability (views → EvA citations) |
| `77bbf97` | CD-03 record-level conflicting-information handling (latent v0.1.0 crash fixed) |
| `fd010fa` | CD-04 dirty-id candidate relationships + CD-07 relationship indexes + calc-disclosure + this report |
| `330441a` | CD hygiene: close sqlite handles in tests and on Store schema-reject path (`-X dev` run now warning-free) |

---

## 5. Regression & integration test results (canonical tree, post-change)

| Suite | Result |
|---|---|
| SOPHiE unit | Ran **110** tests — OK (added traverse-both, row-level evidence, candidate, conflict tests) |
| EvA unit | Ran **104** tests — OK (added conflict-profile, candidate-adjacent, calc-disclosure, profile-phrasing tests) |
| EDDiE unit | Ran 312 tests — OK (skipped=18, documented upstream) |
| EvA evaluate (candidate fabric) | **53/53 correct · 9/9 abstention · 0 unauthorized disclosures · 0 evidence-validity violations** |
| Fresh-clone acceptance (EvA §) | build → validate rc=0 → unittest OK → SYN-CLI-1000 = 29 orders all-evidence-verified → secret-leak refusal rc=5 → `EVA_MODE=corporate` fail-closed → evaluate 53/53 |

Fabric invariants after all changes: 2202 verified relationships (unchanged),
5925 current facts (unchanged), 1804 entities (unchanged), 680 gaps (unchanged),
plus 177 candidate relationships (new) and 46 retained conflicted fact rows (CD-03).

---

## 6. New capabilities & proposed skill improvements

- New product capabilities: single-call bidirectional traversal; row-level
  citable evidence across business views; structured, citable conflicting facts;
  scored near-match candidate relationships (dirty-id resolution without inventing
  entities); a scalability index with a ~1000× measured inbound-traversal
  improvement.
- Persistent skills already acquired at EvA v0.1.0 close-out: `glinx-evidence-backed-qa`
  (VERIFIED); improved `glinx-benchmark-accuracy` (GT double-count failure mode)
  and `glinx-knowledge-fabric` (consumer contract rules).
- **Proposed skill additions (to apply in a follow-up, not yet applied):**
  1. `glinx-knowledge-fabric`: "corrupt-identifier resolution must produce scored
     CANDIDATE relationships with provenance, never auto-verified joins; log the
     raw value as a gap regardless." Include the upgrade-only-to-verified rule.
  2. `glinx-sqlite-performance`: "before claiming a view is slow, EXPLAIN QUERY
     PLAN the traversal; a `SCAN` on the relationship table with a src-leading
     unique index is the tell for missing dst-side coverage."
  3. `glinx-benchmark-accuracy`: "when a latent crash only appears on data shapes
     never exercised in demos (e.g. entities carrying conflicts), add a targeted
     regression before declaring the surface covered."

---

## 7. Known limitations

- SOPHiE build on the canonical corpus returns rc=4 (PARTIAL): 3 unresolved
  adapter errors; every EvA answer keeps static-export + partial-coverage
  limitations.
- SOPHiE-BUG-001 remains present in the frozen v0.1.0 release build (fixed only
  in canonical); the contract quirk retains the original repro.
- PurchaseOrder reference gaps (`SYN-OC-…`, `SYN-RV-…`) have no matching alias;
  left unresolved by design (no invented entities).
- OS-enforced corporate execution boundary remains unverified → corporate-data
  pilot and production remain **NO-GO**.
- No live-LLM demonstration (EVA-B1): interface ready, deterministic provider
  active, local adapter stub-tested only.
- EDDiE synthetic corpus is gitignored but regenerable
  (`scripts/generate_synthetic.py`); regenerated binaries differ by embedded
  timestamps, so byte-exact ground truth must not assume file hashes.

---

## 8. Recommended next development activities

1. Confirm the CD-01 checkpoint hash in the public log and whether the EDDiE
   `PY`-fallback test edit is committed (verify, do not assume).
2. Extend candidate-relationship surfacing into EvA answers as an explicit,
   low-confidence "possible link" section (still never merged into strict totals).
3. Add a corpus-driven integration test that asserts candidate counts and the
   never-auto-verified invariant end-to-end (EDDiE → SOPHiE → EvA).
4. Profile the SOPHiE subprocess transport (the actual end-to-end bottleneck)
   and evaluate a persistent-server or batch-invocation mode behind the same CLI.
5. Deepen conflicting-information handling: rank conflicting claims by evidence
   count/recency in the answer narrative (both still cited).
6. If an administrator ever issues a key to EvA (EVA-B1 lifted), run a live
   local-LLM demonstration and reconcile it against the deterministic baseline —
   without ever accessing existing credentials.

---

## 9. Security & compliance statement

Exclusively synthetic enterprise information was used. No MR corporate data,
corporate hard drive, production servers, databases, email or network shares were
accessed. No sudo, no destructive/recursive deletion, no security-permission or
Docker/kernel/AppArmor changes, no privileged services. No cryptographic keys or
credentials were accessed; the local LLM endpoint key was never used. No external
AI providers or cloud LLMs were invoked. No Git history was rewritten and **no
git push / GitHub upload / remote release** was performed — GitHub remains at
`4fba467`. The original separate engine repositories were preserved untouched.
No new dependencies were installed (stdlib + SQLite only). Enterprise information
was treated as untrusted data throughout.
