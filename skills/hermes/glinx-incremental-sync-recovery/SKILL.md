---
name: glinx-incremental-sync-recovery
description: "Use when syncing enterprise sources without full rebuilds."
version: 1.0.0
author: Hermes Agent (GLINX CD-004)
license: MIT
metadata:
  hermes:
    tags: [glinx, synchronization, recovery, sqlite]
    related_skills: [glinx-knowledge-fabric, glinx-acceptance-testing]
---

# Incremental Enterprise Sync with Failure Recovery

## When to Use
Coordinating repeated source deliveries (full/partial/incremental) into a
knowledge fabric without rebuilding everything, and proving the system
survives interruption. VERIFIED: GLINX CD-004/CD-014
(repo /home/glinx-admin/Desktop/glinx.ai, commits fcb88f7..d62ca4f;
SOPHiE/sophie/sync/engine.py, tests/test_sync*.py, tests/test_cd4_hardening.py,
scripts/acceptance_cd4.py).

## Core procedures
1. **Delivery = registered intent + apply.** register_delivery(source, id,
   seq, kind, staging_root, actor) persists the intent (sync_delivery row);
   apply executes it. Duplicate deliveries are idempotent (same digest ->
   no_change, ~10 ms); out-of-order seq refused, not reordered.
2. **Never infer deletion from partial exports.** kind='partial' absences
   are counted, never retracted; only kind='full' snapshot absence may
   retract. Assert this in tests with a partial delivery that omits whole
   datasets (acceptance step: PO facts identical before/after partial).
3. **Candidate mirror, swap after commit.** Build into a candidate
   location; swap mirror/file-state only AFTER the generation transaction
   commits. An interrupted apply leaves the previous committed generation
   fully queryable.
4. **Fault-injection recovery test.** Env hook (SOPHIE_FAULT_AT=build:commit)
   mid-apply must produce: status 'failed' (not an exception to the
   operator), a sync_failed op_event, unchanged facts, committed-generations
   list still [1..N], and a retry (force_retry=True) that succeeds. The
   aborted attempt consumes a generation NUMBER but abandoned generations
   never appear in comparisons (query committed only).
5. **Bounded monitoring op, mutating CLI.** Read side (sync_deliveries) is a
   contracted QueryAPI op; apply/register stay operator CLI — the analysis
   surface cannot mutate sync state.
6. **Report honestly per delivery:** applied | no_change | failed (+ reason),
   generation created, rows new/changed/unchanged/missing. Missing !=
   deleted; unavailable != missing != retracted != superseded.

## Pitfalls (all hit in CD-004)
- Expecting 'applied' for a partial re-export of unchanged content: honest
  answer is no_change and NO new generation — fix the test, not the engine.
- Generation numbering after abandonment: comparisons must filter
  status='committed'; assert abandoned ids absent, not sequence contiguity.
- Mirror swap before commit = corrupt published state on crash.
- Silent retry loops mask durable source failures; record every failure as
  an op_event and surface it in ops_status.

## Validation
Suite includes: idempotent duplicate, out-of-order refusal, partial!=delete,
interrupted apply + intact prior generation + successful retry, no-change
fast path measured, and an A/B/C(+partial) acceptance scenario with
independent raw-CSV expectations.
