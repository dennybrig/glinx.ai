---
name: glinx-declarative-workflows
description: "Use for reusable analytical workflows with no code path."
version: 1.0.0
author: Hermes Agent (GLINX CD-004)
license: MIT
metadata:
  hermes:
    tags: [glinx, workflows, allowlist, analysis]
    related_skills: [glinx-knowledge-fabric, glinx-restricted-execution-gateway]
---

# Reusable Analytical Workflows as Pure Data

## When to Use
Persisting validated investigative methodologies ("supplier performance",
"data-quality assessment") that re-execute against new knowledge
generations — without any code-execution surface. VERIFIED: GLINX CD4-008
(repo /home/glinx-admin/Desktop/glinx.ai, SOPHiE/sophie/workflows/engine.py,
tests/test_workflows.py, seeds via scripts/seed_workflows.py; commit 7d9527c).

## Core procedures
1. **Plan = list of {step, op, args} where op must be in the QueryAPI
   allowlist.** Refuse at REGISTER time, not run time — an evil definition
   never becomes a stored artifact. Required metadata enforced (workflow_id,
   version, name, objective, plan); resource_limits.max_steps bounded.
2. **Definitions vs results are separate tables.** A workflow stays valid
   while its runs go stale; runs are immutable, generation-stamped rows
   (never overwritten), so historical comparison 'run @ gen2 vs @ gen4'
   works.
3. **Parameter schema is declared**, typed, bounded; missing required
   params and unknown params are refusals; parameter values flow only into
   allowlisted op kwargs (never SQL/code).
4. **Actor is mandatory** for register and run (no anonymous methodology).
5. **Accept arbitrary JSON defensively:** workflow_register must normalize
   string-vs-dict and malformed JSON into error envelopes — AttributeError
   escaping the API was a real defect (fixed with normalization; tested).
6. **Emit an op_event on every run** (workflow_id + status only — ids, no
   payload) for observability.

## Pitfalls
- 'metrics' style op names guessed in tests — validate plans against the
  ACTUAL allowlist export (sophie.cli.ALLOWED_OPS), and let the drift test
  catch renames.
- Steps missing the sequence key: schema is {step, op, args?}; enforce a
  clear refusal ('steps need {step, op, args?}').
- Re-running a workflow must not mutate the definition or previous runs.

## Validation
Tests: evil op refused at register; oversized plans refused; param
injections bounded; run persisted with generation stamp; definition survives
new generations; runs immutable; api accepts both dict and JSON string.
