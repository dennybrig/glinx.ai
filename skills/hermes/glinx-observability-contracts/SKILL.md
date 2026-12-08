---
name: glinx-observability-contracts
description: "Use for operational status/events and future-UI op contracts."
version: 1.0.0
author: Hermes Agent (GLINX CD-004)
license: MIT
metadata:
  hermes:
    tags: [glinx, observability, contracts, ui-backend]
    related_skills: [glinx-knowledge-fabric, glinx-evidence-backed-qa]
---

# Operational Observability and UI-Backend Contracts (No Frontend)

## When to Use
Making GLINX internal state answerable by humans and future UIs without
building a frontend or leaking anything. VERIFIED: GLINX CD4-011/012/013
(repo /home/glinx-admin/Desktop/glinx.ai, SOPHiE/sophie/ops.py,
EvA/schema/glinx_ui_contracts_v1.json, reports/UI_ARCHITECTURE.md,
EvA/tests/test_architecture_cd4.py; commits 9a6af96, c5be3bd).

## Core procedures
1. **ops_status = observed state only:** schema version, current + committed
   generations, entity/fact/relationship/document counts, DQ by severity,
   sources with staleness fields, last delivery, recent workflow runs,
   org-memory counts, limitations list. Never simulated progress, never a
   fake model-provider status — deflect honestly ('model-provider status is
   owned by EvA').
2. **op_event = ids and kinds only** (workflow_id, memory_id, status);
   bounded detail; no credentials, no source values, no conversation
   content. Assert with leak needles ('/home/', 'password', '.db',
   '-----BEGIN') over the serialized envelope.
3. **UI contracts as JSON:** screens -> contracted ops mapping + honesty
   principles as machine-readable invariants (envelope status = UI state;
   limitations always rendered; absent != zero; writes need accountable
   actor; static != live). Drift tests enforce screens<->ops both
   directions, intent vocabulary<->planner<->answer-layer coverage, and
   engine independence (no cross-engine imports; no fourth engine).
4. **Read-only monitoring ops, mutations stay operator CLI** (sync
   apply/register deliberately not UI-exposed until audited decision ops
   exist).
5. **Bounded everything:** list limits clamped internally (limit=10**9 ->
   <=500 rows) — resource exhaustion is a security property.

## Pitfalls
- Status reports that include absolute paths or config values (leak test
  every status surface).
- Contract JSON growing ops that the API lacks (or vice versa) — one drift
  test, both directions, in CI.
- Mocking provider health in an enterprise tool reads as a promise; report
  the deflection instead.

## Validation
Leak-needle tests on ops_status/ops_events; bounds tests; contract<->API
drift suite green; UI architecture doc enumerates blockers (auth service,
transport, audited decision ops, settings governance, per-user scoping).
