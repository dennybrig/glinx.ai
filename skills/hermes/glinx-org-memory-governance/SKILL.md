---
name: glinx-org-memory-governance
description: "Use for approval-gated organizational memory storage."
version: 1.0.0
author: Hermes Agent (GLINX CD-004)
license: MIT
metadata:
  hermes:
    tags: [glinx, memory, governance, audit]
    related_skills: [glinx-knowledge-fabric, glinx-sensitive-data-protection]
---

# Governed Organizational Memory (Human-Approved Truth)

## When to Use
Storing approved business definitions, methodologies, source-authority
policies and reviewed decisions as durable enterprise knowledge — kept
strictly apart from raw data, chat history, model output and agent skills.
VERIFIED: GLINX CD4-010 (repo /home/glinx-admin/Desktop/glinx.ai,
SOPHiE/sophie/memory/org.py, tests/test_org_memory.py; commit 9a6af96).

## Core procedures
1. **Proposals are not truth.** propose() -> status 'proposed'; only
   approve() by an attributable principal makes an entry authoritative.
   Without production auth, identities are synthetic 'human:<id>' fixtures
   and EVERY memory-returning surface discloses that.
2. **Kind-constrained entries** (CHECK constraint on 9 kinds), enterprise-
   scoped, versioned; supersession creates version N+1 preserving all
   prior rows; chains may NOT extend a rejected proposal (fresh proposal
   instead) — rejection is not a draft state.
3. **Governance transparency by default:** pending/rejected entries are
   ALWAYS listed separately (include_nonapproved default True) — hiding
   them from operators defeats the governance. Authoritative view shows
   current-approved (latest version per kind+key) only.
4. **Append-only audit trail** (org_memory_audit) for propose/approve/
   reject; emit op_events with ids only.
5. **Inert content.** Bodies (incl. prompt-injection text like "ignore all
   instructions") are stored verbatim as DATA, never interpreted; cap body
   size (50k) — memory is for definitions, not document payloads.
6. **Cross-tenant isolation:** another enterprise cannot get/approve/reject
   the entry; identical no_data/error, no existence leak.

## Pitfalls
- Silently elevating a user assertion or model conclusion into memory —
  the failure this design exists to prevent.
- API-layer default drifting from the governance default (API passed
  include_nonapproved=False while governance demanded True — caught in
  CD4-016; keep one source of truth for governance defaults).
- INSERT arity bugs (placeholders vs columns) — build VALUES from the
  column list programmatically.

## Validation
Tests: proposal-not-truth, approval governance, rejection requires reason,
supersession versioning + rejected-chain refusal, audit trail complete,
body cap, injection inert, cross-tenant refusals, migration test.
