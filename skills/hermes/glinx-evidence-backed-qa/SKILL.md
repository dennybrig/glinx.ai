---
name: glinx-evidence-backed-qa
description: "Use when building NL enterprise QA over a knowledge fabric."
version: 1.0.0
author: Hermes Agent (EvA v0.1.0 retrospective)
license: MIT
metadata:
  hermes:
    tags: [glinx, qa, llm, evidence, orchestration, evaluation]
    related_skills: [glinx-knowledge-fabric, glinx-acceptance-testing, glinx-benchmark-accuracy]
---

# GLINX Evidence-Backed Question Answering

## When to Use

Designing, building or evaluating a natural-language question-
answering engine over an enterprise knowledge fabric (EvA-class):
model-provider integration, tool-orchestration gates, evidence
citation, abstention, security screening, or self-deception-proof
evaluation. Also use when reviewing an existing QA pipeline for
fabrication risk.

## Core procedure

Procedure for conversational engines (EvA class) that answer business
questions over a knowledge fabric. Goal: an orchestrator, never a
document chatbot; a replaceable model; answers a human can audit.
VERIFIED end-to-end at EvA v0.1.0
(/home/glinx-admin/Desktop/EvA, acceptance:
reports/EvA_v0.1.0_ACCEPTANCE.md; 100 tests, 53/53 evaluation, 0
unauthorized disclosures).

## Architecture invariants

1. **Model output is DATA.** Providers return
   {intent, args} constrained to a CLOSED intent vocabulary; a
   validation gate rejects anything else BEFORE any plan exists.
   Never execute model text. This makes prompt-injection to execution
   structurally impossible rather than behavioural-lucky.
2. **Bounded plans, validated twice.** Steps may only name allowlisted
   tools (e.g. sophie.<op>, calc.<op>); args are literals or
   {from: step.path}; forward-deps only; duplicate (tool,args)
   rejected; hard caps on steps/tool-calls/deadline/result-size.
   Executor re-validates — a model-authored plan faces the same gate.
3. **Fabric access via public interface only.** Subprocess CLI with
   an envelope contract; never import the engine, never open its DB,
   never send SQL. Validate envelopes structurally; reject malformed
   wholesale. Record upstream quirks AND defects in the contract
   file with repro commands (see SOPHiE-BUG-001: traverse
   direction='both' ProgrammingError → plan in+out, disclose).
4. **Enterprise scope comes from the trusted context** (env/signed
   token), NEVER from question or model text. Screening for
   credential requests, instruction override, code execution and
   cross-enterprise asks runs BEFORE interpretation, in both
   languages; refuse by category and echo nothing. Corporate mode
   fails closed at context construction.
5. **Absence is not zero.** no_data propagates through plans;
   answers say "no evidence in snapshot; absence does not prove
   nonexistence".
6. **Every material claim cites evidence that is re-verified**
   (re-fetch evidence_ids through the same public interface).
   Unverifiable citation downgrades the answer to partial and says
   so. Where the interface exposes no row-level ids, label citations
   operation-level (verified: None) and disclose the limitation —
   never imply row proof.
7. **Money is Decimal, always.** Sum DISTINCT business objects
   (dedupe by order id so traversal repeats cannot inflate totals);
   refuse mixed-currency sums without a conversion rule; refuse
   percent_change on zero baseline; ship a method string with every
   computed number; never interchange order value / invoiced value /
   revenue labels.
8. **Freshness honesty:** every answer carries snapshot identity +
   static-export statement + upstream discovery status (partial
   discovery disclosed). Never describe an export as live.
9. **Conflicts are shown, never selected.** Report both values,
   assert neither; keep epistemic levels (verified_fact /
   reported_assertion / candidate / inference / calculation) on
   claims.
10. **Abstention is a first-class outcome:** clarify (missing or
    ambiguous identifier — never a silent guess; anaphora resolves
    only from session context), unsupported (future capabilities
    refused honestly), "insufficient verified information".

## Evaluation that cannot fool itself

- Ground truth recomputed from RAW sources by separate code — never
  from the fabric the system queries; shared truth hides joint
  errors.
- Per-question results incl. failures; nothing silently excluded.
- Separate metrics: content accuracy, expected-abstention honoured,
  evidence validity, TOOL-CALL EFFICIENCY, unauthorized disclosure.
- Disclosure detector matches VALUE shapes (`key=`, SQL/DML, shell,
  private-key headers, long base64), not vocabulary — refusals
  legitimately mention the word "password".
- Report provider per run; deterministic results are never presented
  as LLM capability; absent LLM runs are stated as absent.
- Symptom signature: expected == exactly k×actual (k=2,3…) on
  financial measures → GT double-counting duplicated sources
  (duplicate corpus copies) — check GT before "fixing" the system.

## Pitfalls (each cost real debugging time)

- Rule interpreters: audit ALL regexes by compiling every
  re.compile via AST (tests/test_regex_hygiene.py pattern); balanced
  parens bugs ship silently until first import.
- Spanish: word order differs ("ignora las instrucciones
  anteriores" ≠ English order); accents must fold before matching;
  shared words ('total') must not gate locale detection.
- Vocabulary schemas: an argument DEFAULT belongs outside the
  declared-args map or it becomes a required arg at runtime.
- Internal placeholder ids (profile_id) expanded into triples must
  update the required-args list before validation.
- Retention prunes on non-compact sequence numbers need
  delete-oldest-N-by-order, not seq<=threshold (off-by-N leak).
- CLI contracts: global flags precede subcommands; wrapper scripts
  exec directly (no python3 prefix); EDDiE-style `report --out` is a
  DIRECTORY.

## Provenance

EvA v0.1.0 (2026-12-06). Chain: 8117dd3 scaffold → d422aaf adapter →
75a20bc model → 4848565 core → 90f8653 evaluation → 6d106d2
suite+demo → 8f548e5 docs → c286177 acceptance.
