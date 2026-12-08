# GLINX Capability Acquisition — CD-004

Date: 2026-12-08. Protocol: `glinx-capability-acquisition` v1.1.0
(mirror-proposal mode: proposals live in this repository's skill mirror
`skills/hermes/`; the active HERMES library was NOT modified — see
verification below).

Repository: `/home/glinx-admin/Desktop/glinx.ai`
Cycle commits: `7d9527c` → `a5bca6d` → `457bd84` → `9a6af96` → `c5be3bd`
→ `822903b` → `d62ca4f` → (+ docs commits). Baseline: `fcb88f7`.

## Newly acquired capabilities (all VERIFIED by executed tests/evals)

| # | Capability | Status | Executable interface | Implementation | Validation evidence |
|---|------------|--------|---------------------|----------------|---------------------|
| 1 | Incremental enterprise synchronization (full/partial/incremental deliveries, idempotency, out-of-order refusal, interrupted-apply recovery) | VERIFIED | `sophie sync plan\|apply\|status`; `sync_deliveries` query op | `SOPHiE/sophie/sync/engine.py` | tests/test_sync*.py; test_cd4_hardening.py 10–11 (fault injection + retry); acceptance D1–D4 |
| 2 | Dependency-aware invalidation (conservative closure, non-destructive, read-time cache gate) | VERIFIED | ops `impact_analysis`, `invalidate_affected`, `view_stale_dependencies` | `SOPHiE/sophie/dependencies/impact.py` | tests/test_dependencies.py (7); acceptance step 10 (exact count equality) |
| 3 | Enterprise data-quality intelligence (versioned rules, findings model, per-generation reassessment) | VERIFIED | ops `dq_assess/dq_findings/dq_summary/dq_resolve` | `SOPHiE/sophie/dq/` | tests (DQ suite); acceptance steps 9/13; EvA data_quality intent end-to-end |
| 4 | Explainable anomaly detection with independent ground truth (precision/recall measured, exception governance) | VERIFIED | ops `anomaly_scan`, `anomaly_exception_*` | `SOPHiE/sophie/anomalies/detectors.py`, `scripts/anomaly_eval.py` | precision 1.0, recall 1.0, 0 FP/0 FN vs raw-CSV oracle; 180 dirty rows counted under CAP=200; exception suppressed-not-deleted |
| 5 | Reusable declarative analytical workflows (plan=allowlisted data, bounded runs, immutable generation-stamped results) | VERIFIED | ops `workflow_register/list/run/runs/result` | `SOPHiE/sophie/workflows/engine.py` | tests/test_workflows.py (9); test_cd4_security 37–38; acceptance step 11 |
| 6 | Longitudinal generation comparison with honesty taxonomy (new activity vs late-arriving history vs cause_unknown) | VERIFIED | ops `generations_list/compare` | `SOPHiE/sophie/knowledge/longitudinal.py` | tests/test_longitudinal.py (9); acceptance step 15 (21 new activity, 0 misclassified, 2 honest cause_unknown) |
| 7 | Governed organizational memory (approval-gated, versioned, auditable, cross-tenant isolated) | VERIFIED | ops `memory_propose/approve/reject/get/list/audit` | `SOPHiE/sophie/memory/org.py` | tests/test_org_memory.py (14); test_cd4_hardening 20–23; test_cd4_security 33 |
| 8 | Operational observability (ids-only op_events, honest ops_status incl. deflections) | VERIFIED | ops `ops_status`, `ops_events` | `SOPHiE/sophie/ops.py` | test_cd4_security 30–31/39 (leak needles, bounds); acceptance step 17 |
| 9 | UI-backend contracts + architecture drift enforcement (screens↔ops, intent coverage, engine independence) | VERIFIED | `EvA/schema/glinx_ui_contracts_v1.json`; drift suite | `EvA/tests/test_architecture_cd4.py` (11 checks) | green at c5be3bd..d62ca4f |
| 10 | Transactional failure recovery under fault injection (generation integrity, retry semantics) | VERIFIED | `SOPHIE_FAULT_AT` hook (test-only) | sync/builder paths | test_cd4_hardening 10–11 (prior generation intact; retry applied; abandoned gen invisible) |
| 11 | Bounded new-capability benchmarking (wall/RSS/storage/p50/p95 per CD4 surface) | VERIFIED | `SOPHiE/scripts/bench_cd4.py` | — | `reports/benchmarks/cd4_bench.json` (sync 688 ms; ops_status p95 0.50 ms; evidence p95 0.018 ms; RSS +7.7 MB) |
| 12 | Integrated multi-generation acceptance with independent expectations (33 checks) | VERIFIED | `SOPHiE/scripts/acceptance_cd4.py` | — | `reports/acceptance/cd4_acceptance.json` 33/33 from clean build |

## Skills mirror (proposals — NOT installed into the active library)

New (in `skills/hermes/`, awaiting human authorization):
- `glinx-incremental-sync-recovery`
- `glinx-dependency-invalidation`
- `glinx-quality-anomaly-intelligence`
- `glinx-declarative-workflows`
- `glinx-org-memory-governance`
- `glinx-longitudinal-comparison`
- `glinx-observability-contracts`

Improved (mirror copies updated with CD-004 sections):
- `glinx-knowledge-fabric` (mapped-attribute names, relationship-based
  attribution, cumulative ledgers, envelope nesting)
- `glinx-acceptance-testing` (expectation-bug vs defect discipline)
- `glinx-sensitive-data-protection` (cross-tenant suppression leak)

**The mirror is intentionally ahead of the active library.** Installing
these requires explicit human authorization (CD-018 constraint).

## Active-library change verification

SHA-256 of every active `glinx-*` SKILL.md was recorded before mirror work
(`~/.hermes/cache/scratch/cd4/active_skill_hashes_before.txt`) and
re-verified after (see close-out below). No skill_manage create/patch was
executed against the active library during CD-004 close-out; all CD4
skill writes targeted `skills/hermes/` in the repository.

## Security notes
- Registry grants no execution permissions; all interfaces are
  allowlisted QueryAPI ops or repo scripts.
- No secrets, credentials, paths to corporate data, or conversation
  content in skills or registry (diff scan: clean).
- Corporate pilot and production remain NO-GO.
