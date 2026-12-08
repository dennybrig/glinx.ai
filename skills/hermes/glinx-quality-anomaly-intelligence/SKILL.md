---
name: glinx-quality-anomaly-intelligence
description: "Use for data-quality rules and explainable anomaly signals."
version: 1.0.0
author: Hermes Agent (GLINX CD-004)
license: MIT
metadata:
  hermes:
    tags: [glinx, data-quality, anomaly-detection, ground-truth]
    related_skills: [glinx-benchmark-accuracy, glinx-sensitive-data-protection]
---

# Enterprise Data-Quality and Anomaly Intelligence (Deterministic)

## When to Use
Finding weaknesses and unusual conditions in enterprise data with rules a
human can audit, measured against INDEPENDENT ground truth. VERIFIED: GLINX
CD4-006/007/016 (repo /home/glinx-admin/Desktop/glinx.ai,
SOPHiE/sophie/dq/, sophie/anomalies/detectors.py, scripts/anomaly_eval.py,
synthetic/anomalies/ground_truth.json; precision 1.0 recall 1.0 on planted
set; commits a5bca6d..d62ca4f).

## Core procedures
1. **Versioned rule registry.** Every finding carries rule_id+version,
   source, dataset, affected records, severity, evidence ids, detection
   timestamp, generation, suggested investigation, resolution status.
   Rules are data (dq_rule), findings re-assessed per generation.
2. **Signals, never conclusions.** Anomaly output wording is enforced in
   code AND tests: "signals for human investigation, never conclusions of
   fraud or misconduct". Distinguish verified discrepancy / rule violation
   / statistical anomaly / candidate / incomplete info / legitimate
   exception.
3. **Independent oracle.** Ground truth computed from RAW source rows by a
   separate generator script — never from the fabric being scored.
   Measure precision/recall against it; keep CAP truncation disclosed and
   prove dirty rows beyond CAP are still counted.
4. **Exceptions suppress REPORTING only.** A legitimate exception hides the
   signal, never deletes the observation — and exceptions MUST be
   enterprise-scoped. A global exception registry is a cross-tenant
   governance failure: legacy unscoped records must suppress NOTHING and be
   disclosed in every listing/scan (found and fixed in CD4-016).
5. **DQ and anomaly ledgers differ.** Broken references land in the
   reference-gap ledger (error_log) at build time, not necessarily as dq
   findings — test against the correct surface.
6. **Honest empty/edge states:** healthy data -> empty findings list (not
   error); single-generation or no-signal -> no_data with reason.

## Pitfalls
- Scoring detection quality against fabric tables = circular; always raw.
- Lexicographic CAP truncation drops rows unpredictably — sort by score/id.
- Exception checks applied before enterprise scoping (cross-tenant leak of
  SILENCE, subtler than data disclosure).
- Test fixture ids must exist in the fixture's own join population —
  a planted 'dirty' id that matches nothing changes what you measure.

## Validation
Precision/recall eval script exits non-zero unless expectations met;
exception add/remove/list round-trip per enterprise; legacy records
disclosed and inert; CAP behavior asserted; wording assertions in tests.
