---
name: glinx-longitudinal-comparison
description: "Use to compare enterprise knowledge across generations honestly."
version: 1.0.0
author: Hermes Agent (GLINX CD-004)
license: MIT
metadata:
  hermes:
    tags: [glinx, temporal, generations, comparison]
    related_skills: [glinx-knowledge-fabric, glinx-evidence-backed-qa]
---

# Longitudinal Knowledge-Generation Comparison

## When to Use
Answering "what changed since our previous analysis?" across committed
knowledge generations while separating REAL business change from
discovery/coverage artifacts. VERIFIED: GLINX CD4-009 (repo
/home/glinx-admin/Desktop/glinx.ai, SOPHiE/sophie/knowledge/longitudinal.py,
tests/test_longitudinal.py, acceptance step 15 at d62ca4f).

## Core procedures
1. **Point-in-time visibility rule:** fact visible at generation g iff
   created<=g AND not (retracted with retracted_at<=g) AND not (superseded
   by a row created<=g). Legacy un-stamped retracts are invisible and
   DISCLOSED, never assumed.
2. **Classification taxonomy, never guessed:** new_business_activity (facts
   whose business effective date is after the earlier generation's horizon)
   vs late_arriving_history (effective date BEFORE horizon — newly
   DISCOVERED, must never be described as newly OCCURRING) vs value_change
   vs retraction vs coverage_change vs cause_unknown (no business date ->
   say cause_unknown; do not guess).
3. **Response shape discipline:** counts nest under facts/entities/
   relationships/classification — print one live envelope before writing
   consumers or acceptance assertions.
4. **Insufficient input is no_data, not error.** Fewer than two committed
   generations -> status no_data (exit 0) + committed_generations list +
   actionable reason; caller mistakes (reversed/uncommitted generation ids)
   stay hard refusals.
5. **Retraction cascades count:** retracting an order retracts its line
   facts too — expectations must include the cascade (3 facts became 6).
6. **Comparisons query committed generations only** — abandoned generation
   numbers consumed by failed builds never surface.

## Pitfalls
- Reporting a late-arriving old invoice as 'new activity' — the central
  honesty failure this module prevents.
- horizon dates: use the earlier generation's max effective date, disclose
  it; classification without a horizon is meaningless.
- EvA-side vocabulary must declare the new intent or the router abstains
  ('intent not in vocabulary'); optional args need '?'/'default' in their
  declared type string or the validator rejects them.

## Validation
Two-generation fixture: 1 new activity + 1 late history + 1 value change +
1 retraction, each asserted in the right class; no_data path on
single-generation fabric (also via EvA end-to-end); cascade counts.
