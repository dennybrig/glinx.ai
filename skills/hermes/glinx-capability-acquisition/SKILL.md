---
name: glinx-capability-acquisition
description: "Use after GLINX assignments to persist learning as skills."
version: 1.0.0
author: Hermes Agent (EDDiE v0.1.0-0.1.3 retrospective)
license: MIT
metadata:
  hermes:
    tags: [glinx, learning, skills, retrospective, capability]
    related_skills: [autonomous-project-build, glinx-acceptance-testing]
---

# GLINX Capability Acquisition Protocol

## When to Use

At the close of a substantial GLINX development assignment (release
accepted, tests green, evidence committed), or when a supervisor asks for
capability acquisition / retrospective learning.

## Purpose

After a substantial development assignment ends, convert what was learned into
persistent, discoverable capability: native skills (procedural knowledge),
a capability registry (executable artifacts), and a supervisor report.
Objective: cumulative procedural intelligence — every completed GLINX project
leaves the agent more capable. This does NOT modify model weights; durability
comes from files on disk.

## Prerequisites

- A completed assignment with Git history, tests, and acceptance evidence.
- Working skills directory writable via `skill_manage` (default
  `~/.hermes/skills/`; creation goes there automatically).
- The project's acceptance report and PROGRESS.md as source material.

## Procedure

1. **Identify newly acquired capabilities.** List what you can now do that you
   could not before: techniques, architectures, tooling workflows, failure-
   mode recognitions. Mine git log, acceptance reports, ADRs, test suites.
2. **Separate transferable from project-specific.** Transferable = procedure
   that survives a domain change (e.g. "digest-pin images; mutable tags are
   never authority"). Project-specific = facts (e.g. "EDDiE uses p2-t130").
   Skills carry the procedure; project facts stay in the project's docs, which
   skills may cite as provenance references.
3. **Review successes AND failures.** Failure modes are the highest-value
   content: record symptom → root cause → fix pattern (e.g. "skipped stage
   silently upgraded partial analysis to complete").
4. **Validate before encoding.** Only encode procedures that were actually
   exercised and passed. Mark each capability VERIFIED (executed tests /
   reproduced results) or PROPOSED (designed, not executed on this host).
   Never encode a known-defective implementation, and never let a PROPOSED
   item silently read as verified — use an explicit ledger.
5. **Create or update native skills.** Audit `skills_list` first; improve an
   existing skill when it already covers the area (e.g. long-build discipline
   → autonomous-project-build). New GLINX skills take the `glinx-` prefix.
   One skill per coherent procedure, not one per project. Keep descriptions
   trigger-first and ≤60 chars (the skill index clips longer).
6. **Register executable artifacts.** For reusable deterministic software
   (CLIs, audit scripts, benchmark harnesses), add a capability-registry
   entry pointing at the source (do not copy code): name, description, path,
   interface/parameters, dependencies, security requirements, test coverage,
   validation status, version + Git commit, known limitations.
   A registry entry never grants new execution permissions.
7. **Record decisions and lessons.** Architecture decisions belong in the
   project's DECISIONS/ADR file; cross-project lessons belong in the relevant
   skill's pitfalls section.
8. **Preserve versioned evidence.** Skills cite evidence by path + commit id,
   never by copying transcripts. Never store keys, tokens, passwords,
   connection strings or corporate data in a skill. Never copy conversation
   transcripts into the skills library.
9. **Verify discoverability.** Run `skills_list` and confirm each new skill
   appears with its description; `skill_view(name)` each one to confirm it
   loads; if a report names file locations, verify they exist on disk.
10. **Report to the human supervisor.** Existing skills reviewed, new skills
    created, skills improved, exact persistent paths, registered artifacts,
    validation evidence, remaining capability gaps, and how to invoke from a
    fresh session. Security-sensitive skills are marked as requiring human
    review before being treated as trusted operational procedure.

## Capability registry format

Per-entry fields: Capability | Description | Source location | Interface and
parameters | Dependencies | Security requirements | Test coverage | Validation
status (VERIFIED / PROPOSED / PARTIAL) | Version + Git commit | Limitations.
Reference in-repo implementations rather than duplicating code.

## Security constraints

- No secrets, key material, tokens or corporate information in skills.
- No modifications to host privileges, Docker permissions or security policy
  as part of learning activities.
- No editing of Hermes core source; skills are the extension surface.
- No automatic publication or synchronization of skills to external services.
- Preserve prior releases and acceptance evidence; never "tidy" them away.
- New security-sensitive skills: state clearly they await human review before
  operational trust.

## Validation

- `skills_list` shows every new skill (name + description).
- `skill_view(name)` returns parseable SKILL.md for each.
- `grep -rniE '(BEGIN OPENSSH|api[_-]?key|password|secret[_-]?key|token)'
  ~/.hermes/skills/` returns nothing project-related.
- Registry entries' paths and commit ids resolve (`git cat-file -e <id>`,
  `test -f <path>`).

## Acceptance criteria

Every deliverable exists on disk; every skill discoverable; the report
distinguishes VERIFIED from PROPOSED; a fresh session can find and apply the
knowledge using only native skill mechanisms.

## Invocation from a new session

Add to any GLINX assignment closing section: "On completion, execute the
glinx-capability-acquisition skill before the final report." The skill loads
by name via skill_view; no registration step is needed beyond creation.

## Provenance

Established at the EDDiE v0.1.3 close-out (repo
/home/glinx-admin/Desktop/EDDiE, commit 60dc840; registry in
reports/GLINX_CAPABILITY_ACQUISITION.md there). Re-executed at the SOPHiE
v0.1.0 close-out (/home/glinx-admin/Desktop/SOPHiE) — the protocol held as
written: audit existing skills first, improve in place, create only
class-level additions, verify every registry path/commit before publishing.
