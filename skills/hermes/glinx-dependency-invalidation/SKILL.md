---
name: glinx-dependency-invalidation
description: "Use when source changes must invalidate derived knowledge."
version: 1.0.0
author: Hermes Agent (GLINX CD-004)
license: MIT
metadata:
  hermes:
    tags: [glinx, dependencies, invalidation, cache]
    related_skills: [glinx-knowledge-fabric, glinx-evidence-backed-qa]
---

# Dependency-Aware Knowledge Maintenance and Invalidation

## When to Use
A source change must mark (not destroy) everything derived from it, and
cached analytics may only be reused when their whole context is still valid.
VERIFIED: GLINX CD-005/CD4 (repo /home/glinx-admin/Desktop/glinx.ai,
SOPHiE/sophie/dependencies/impact.py, tests/test_dependencies.py,
test_cd4_hardening.py; acceptance step 10 at d62ca4f).

## Core procedures
1. **Conservative closure, disclosed.** Exact per-artifact lineage is often
   infeasible; mark entities affected if ANY fact touching them cites
   evidence from an affected dataset (over-approximation BY DESIGN), and
   state the limitation in the response envelope.
2. **Closure walk:** paths -> dataset ids -> evidence ids -> facts ->
   entities -> relationships (+ passages, indexes). Anything you cannot
   trace conservatively invalidates a wider bucket; never narrower.
3. **Invalidate != delete.** invalidate_affected emits invalidation_event
   rows (generation-aware); facts, evidence and history stay. Prove it:
   facts_current count identical before/after (acceptance step 10).
4. **Cache reuse gate at READ time.** A cached analytical answer is valid
   only if question AND evidence IDs AND methodology version AND knowledge
   generation AND authorization context all still match. Implement as
   dependency-snapshot equality checked when the cache is read; metrics
   are NOT pre-marked (exact-per-metric, conservative).
5. **Staleness is queryable:** view_stale_dependencies + freshness/coverage
   envelopes carry the generation they describe; never present stale as
   current.

## Pitfalls
- Reusing a cached answer because the QUESTION string matched — the classic
  failure this whole subsystem exists to prevent.
- Returning impact results at the top level while tests read a nested key
  (and vice versa): print one live envelope before writing assertions.
- _ids() helpers receiving plain ints vs Row objects — coerce both
  (TypeError burned once; test the api surface, not only the function).

## Validation
Tests: closure finds affected facts/evidence for a changed dataset;
invalidation is non-destructive (exact count equality); stale detection
flags the old artifact; cached-answer reuse blocked when any context
component changed; api-surface test passes paths as the CLI would.
