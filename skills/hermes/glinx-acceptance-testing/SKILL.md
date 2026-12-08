---
name: glinx-acceptance-testing
description: "Use when independently accepting a released software build."
version: 1.0.0
author: Hermes Agent (EDDiE v0.1.1-0.1.3 acceptance cycles)
license: MIT
metadata:
  hermes:
    tags: [glinx, acceptance, testing, evidence, go-no-go, regression]
    related_skills: [glinx-data-discovery-engine, glinx-capability-acquisition, autonomous-project-build]
---

# Independent Acceptance Testing & Release Verdicts

## When to Use

Accepting (or re-accepting) a build against a specification: reproducing
independent findings, correcting defects, producing an acceptance report
with GO/NO-GO decisions. Methodology hardened across three EDDiE release
cycles (93→312 tests, three acceptance reports).

## Prerequisites

- Fresh isolated workspace per acceptance run; independently generated test
  keys (`head -c 32 /dev/urandom` → 0600); fresh databases.
- Preserved-evidence directories are read-only by rule: list them, never
  modify, never open their key files, never reuse their DBs.
- The prior release's acceptance report as the reconciliation baseline.

## Core procedures

1. **Test the real interface.** Subprocess CLI invocation — exit codes,
   stdout contract, artifacts on disk — not internal function calls.
   Mandate it explicitly in the plan (EDD-023 lesson).
2. **Reproduce the baseline exactly.** Table every headline metric from the
   prior acceptance and re-measure on a fresh run; numbers must match or the
   delta gets a root cause. Before declaring a regression, re-derive the
   metric's DEFINITION (unique values vs unique (type,value) pairs differ;
   cross-scan sums double-count).
3. **Count discrepancies: investigate, never chase.** Reported 14 vs
   measured 13 (EDD-025): differential analysis found an extra
   EDDiE-authored probe fixture in the old acceptance workspace; detector
   unchanged; errata recorded. Rules: identical per-category totals point at
   fixture/scope, not detection; never modify detection logic to reproduce a
   previously reported number.
4. **Before/after for every defect.** The acceptance report shows the
   failing command/reproduction pre-fix and the same scenario passing
   post-fix, via real executions.
5. **Assertions bend only toward truth.** Never weaken a test to pass; when
   reality contradicts an assumed expectation (an exit code), verify the
   implemented guarantee and assert THAT (keys-status exit 5 case). Every
   changed assertion is documented with reason.
6. **Persist acceptance numbers as you go.** Write each scenario's results
   to a workspace JSON the moment it completes — numbers held only in a
   scratch interpreter die with a crashed cell and force full re-runs.
   Dump real table schemas before writing metric SQL.
7. **Verification commands run verbatim before commit.** Execute the
   report's §verification block end-to-end in a brand-new workspace;
   fix the procedure (not the product) if it breaks scenario identity,
   then re-run the whole block. This catches report bugs that reading
   never would.
8. **Report structure:** requirement-by-requirement findings; root cause +
   corrective implementation; actual results; a VERIFIED-vs-PROPOSED
   ledger; skipped security tests quoting exact blocker strings; remaining
   limitations (honest, e.g. "pattern detection is not comprehensive DLP",
   "pseudonymization is not anonymization"); separate GO/NO-GO verdicts per
   deployment tier; exact non-destructive commands; commit ids.
9. **Verdict discipline.** A release must not claim corporate readiness
   without independently verified OS-enforced isolation. When the
   environment forbids the needed host changes, the NO-GO stands and is
   stated — concealing a skipped security test to soften a verdict is the
   cardinal violation.
10. **Isolation acceptance = empirical probes.** Encode each security
    requirement as a real probe; if the OS capability is unavailable, SKIP
    with the blocker (never simulate passes); separately assert the
    app-level properties that CAN run now (key non-inclusion, source
    integrity, refusal paths).

## Known failure modes

- `unittest … | tail` hiding the suite exit code (use PIPESTATUS).
- Accepting on internal-function tests while the CLI path is broken.
- Reusing the dev database for acceptance (contaminated generations).
- Report procedures that change scan identity mid-scenario (path copy →
  new scan → invalidation appears broken when it is not).
- "0 findings" reported for NOT_EXECUTED states — always distinguish.

## Acceptance criteria

Every spec requirement has: finding, fix, reproduction before/after, test
reference. Baseline metrics reconcile. Verdicts are per-tier and name what
would change them. The verification block has been executed verbatim, and
the tree is clean at a commit that contains the report.

## CD-004 acceptance lessons (VERIFIED at d62ca4f)
- Of 13 first-run failures in the A/B/C scenario, 12 were WRONG
  EXPECTATIONS, not product defects: every assertion needs a live-response
  probe (or schema read) first, and each correction must be justified from
  the contract — never 'invert until green'.
- Distinguish expectation bugs from defects by asking what the CORRECT
  honest behavior would be (partial no-change delivery -> no_change +
  no generation is honest; 'applied' would be the defect).
- Ground truth stays raw-CSV-side: entity counts, per-customer order
  counts computed independently at each snapshot; fabric-side internals
  (ledgers, nested envelopes) asserted only for presence/preservation.

## Provenance

EDDiE v0.1.1/0.1.2/0.1.3 acceptance reports in
/home/glinx-admin/Desktop/EDDiE/reports/ (commits through 60dc840).
VERIFIED methodology — applied three cycles, caught real defects in each.
