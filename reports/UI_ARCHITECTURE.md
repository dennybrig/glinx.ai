# GLINX Administration & User Interface — Architecture (CD4-012)

Status: BACKEND CONTRACTS ONLY. No frontend framework, Node, React or
web server is installed or implied (explicitly out of scope this
cycle). The UI is designed against versioned, machine-readable
operation envelopes that already exist and are regression-tested.

Contract artifact: `EvA/schema/glinx_ui_contracts_v1.json` (v1.0).
A drift test (`EvA/tests/test_architecture_cd4.py`) fails CI if any
screen references an operation that is not in the SOPHiE↔EvA interface
contract (`EvA/schema/sophie_eva_contract_v1.json`, currently v1.15,
58 operations), and vice-versa for the intent surface (vocabulary ↔
planner ↔ answer layer).

## 1. Architectural position

    human ──> [future UI shell]                (NOT built; any tech)
                   │  HTTPS + real auth        (NOT built; blocker)
                   ▼
             [thin API gateway]                (thin: envelope passthrough)
                   │  subprocess / JSON envelopes (today: CLI)
        ┌──────────┼───────────────┐
        ▼          ▼               ▼
      EvA        SOPHiE          EDDiE
   understands  connects       discovers
        │          │               │
        └── versioned contracts only — no cross-engine imports
            (asserted by test_20..test_22, EngineBoundaryTests)

Rules the UI inherits:
  * The UI consumes ONLY allowlisted operations returning versioned
    envelopes. It never opens the SQLite fabric, never builds SQL, and
    never imports engine internals — same discipline EvA follows.
  * Envelope `status` is a first-class UI state:
      ok        → render data + limitations
      no_data   → render honest absence ("absent ≠ zero")
      partial   → render data + mandatory partial banner (exit 4)
      refused   → render governance reason (exit 5)
      error     → render failure; never degrade to a guess
  * `limitations[]` must always be rendered (verbatim or expandable).
    A screen may not present static snapshot data as live state.
  * Write operations require an accountable actor identity and are
    audited engine-side. Today identities are synthetic fixtures
    (`human:<id>`); NO production authentication exists. Until real
    authentication is implemented, any UI exposing writes MUST be
    operator-localhost-only and label itself unauthenticated.

## 2. Screen catalog (10 screens)

| Screen                | Reads (contracted ops)                                    | Writes |
|-----------------------|-----------------------------------------------------------|--------|
| Enterprise overview   | ops_status, freshness, coverage                           | — |
| Ask EvA               | eva ask/sessions envelopes (answer, evidence_refs, conflicts, missing) | — |
| Data sources          | source_list, source_get, sync_deliveries                  | source_register, source_update, source_observation |
| Knowledge explorer    | list_entities, get_entity, traverse, view_history, search_documents, search_hybrid, evidence, generations_list, generations_compare | — |
| Data-quality dashboard| dq_summary, dq_findings, anomaly_scan, anomaly_exceptions_list, view_stale_dependencies | dq_assess, dq_resolve, anomaly_exception_add/remove |
| Candidate review      | view_candidates, view_review_queue                        | candidate_decide (human-only op: UI must carry the human principal; machine plans may never call it) |
| Conflict review       | view_conflicts, view_history                              | (GAP: no audited review op yet — see §4) |
| Analytical workflows  | workflow_list, workflow_runs, workflow_result             | workflow_run, workflow_register |
| Sync monitoring       | sync_deliveries, ops_events, ops_status                   | (none: sync plan/apply stay operator CLI by design) |
| Administrative controls| memory_list, memory_audit, capabilities, ops_status      | memory_propose/approve/reject (approval = human principal mandatory; proposals render visibly as NOT truth) |

Evaluation reports: rendered from `evaluate-v2` JSON output files —
per-track numbers only; the UI must not aggregate them into a single
"accuracy" figure (that would misrepresent a deterministic-surface
measurement as NL understanding).

## 3. What already exists vs. what a UI needs

Exists today (verified, 58 contracted ops + EvA ask/sessions/evaluate):
  * Full read surface for every screen (see contract JSON).
  * Structured operational events (op_event) + status contract
    (ops_status) designed for dashboards.
  * Governance primitives: human-principal memory approvals, audit
    trails, exception registries, candidate decisions.

Missing before ANY non-local UI (blockers, disclosed):
  1. Authentication & authorization service (real principals; today's
     `human:<id>` strings are fixtures — memory surfaces disclose this).
  2. Transport layer (the envelope contract is transport-agnostic;
     today it is exercised over subprocess CLI).
  3. Audited conflict-review write op (see §4).
  4. Admin settings governance (none specified yet; deliberately not
     invented).
  5. Per-user scoping of evidence reads (single-scope today; the
     enterprise scope IS the current boundary).

## 4. Known contract gaps (deliberate, listed not hidden)

  * conflict_review writes: decisions today go through the operator
    `decide` CLI; a UI needs a `conflict_decide` query op with the
    same audit properties. Spec'd as NEXT, not silently wired.
  * No mutable settings op: adding one requires governance review
    equivalent to organizational memory.
  * sync mutation ops (plan/apply) intentionally not in the query
    allowlist: a screen clicking "sync now" without an operator
    workflow is an availability/consistency risk; revisit with a job
    queue + approval flow, not a direct op.

## 5. Evolution path (no dependencies added this cycle)

  Phase 1 (this cycle, done): contract JSON + drift tests + status
  contract + this document.
  Phase 2: stdlib-only local JSON API server (http.server) exposing
  the exact envelope contract read-only for the operator's machine,
  plus the Ask EvA screen over it. Zero new dependencies.
  Phase 3: real frontend framework + auth — requires human
  authorization for dependencies and infrastructure; NO-GO until then.

Reproduction: `cd EvA && python3 -m unittest tests.test_architecture_cd4`
(11 checks: screen↔contract mapping, vocabulary↔planner↔answer
coverage, no cross-engine imports, no fourth engine).
