---
name: glinx-restricted-execution-gateway
description: "Use when agents must request privileged runs safely."
version: 1.0.0
author: Hermes Agent (EDDiE v0.1.3 EDD-033/037)
license: MIT
metadata:
  hermes:
    tags: [glinx, gateway, authorization, execution-spec, least-privilege]
    related_skills: [glinx-secure-container-deployment, glinx-acceptance-testing]
---

# Restricted Execution Gateway Pattern

## When to Use

An unprivileged agent needs operations it must not perform directly
(container launches, privileged runs). Build a request → policy → spec
gateway so agents request by ID and administrators decide. Scaffold
implemented and logic-tested in EDDiE v0.1.3 (EDD-033/037); OS-enforced
deployment is PROPOSED (no docker access on the dev host) — never present
the scaffold as delivering isolation.

## Prerequisites

- Administrator-owned policy file (e.g. 0640, agent cannot read/write);
  agents reference dataset IDs only.
- A boundary runner the agent can execute but cannot influence.
- Explicit decision that no privileged service is installed by the agent
  (deployment = administrator action).

## Core procedures

1. **Request schema: identifiers only.**
   `{request_id, agent_id, dataset_id, operation, options}`. Deny-all field
   policy: any unknown field → `unknown_field` denial; every host-authority
   field name (image, uid, gid, mounts, cmd, shell, env, network,
   privileged, source paths, key paths, limits) refused BY NAME at any
   nesting depth → `forbidden_field`. Operations from a fixed allowlist.
2. **Policy is the only authority.** The ExecutionSpec is built EXCLUSIVELY
   from the administrator policy: image pinned by `name@sha256:` (refuse a
   policy whose image lacks a digest — mutable tags are never authority),
   run uid/gid (refuse 0), exactly the sanctioned mounts, key read-only
   reference, scope, resource limits, result exposure, per-agent grants
   (allowed datasets + operations). Denial taxonomy: unauthorized_principal
   | unauthorized_dataset | unauthorized_operation | unknown_field |
   policy_invalid | invalid_request.
3. **argv injection-proof by construction.** Fixed per-operation argv map;
   user text never reaches argv; no shell anywhere (list-exec only).
4. **Digest-bind the spec.** ExecutionSpec digests argv+identity+mounts+
   limits; the runner re-validates the spec structurally AND by digest —
   a spec rendered from one policy cannot survive tampering or a policy
   change (`spec failed validation or digest verification`).
5. **Separate evaluation from execution.** `evaluate()` decides and builds
   the spec; execution happens ONLY when an executor is explicitly wired.
   The agent-facing CLI wires NONE (returns `status: not_executed`); the
   production executor is administrator-deployed code.
6. **Audit append-only, non-disclosing.** JSONL events `authorization`
   {request_id, agent_id, dataset_id, operation, decision, code,
   spec_digest} and `execution` {..., returncode, spec_digest}. Never argv,
   paths, or secrets in audit lines.
7. **Result exposure policy.** `summary_only` responses carry counts and
   statuses only — no file paths, no argv, no report content (test that
   envelope contains zero paths).
8. **Runner takes only `--spec`.** Delete (not guard) every legacy knob:
   positional paths, trailing command args, image/uid/gid environment
   overrides, repo mounts. Unknown argument → exit 3 with usage.

## Known failure modes

- v0.1.2 predecessor accepted positional source/output + trailing args +
  `EDDIE_IMAGE/UID/GID` env overrides — agent-influenced authority; removal
  of the knobs, not validation of them, is the fix.
- Accepting a spec without digest re-verification → stale/tampered spec
  replay.
- "Mocked gateway tests prove isolation" — they prove request/policy logic
  ONLY; OS-enforcement must be tested empirically or declared PROPOSED.

## Security constraints

Gateway policy + binary administrator-owned; agent account never in the
docker group; no privileged service installed from the agent account; a
Docker context alone is not an authorization boundary.

## Validation

Subprocess tests: unknown/forbidden field refusals; unauthorized
principal/dataset/operation denials with audit lines; tampered spec rejected
at the runner; runner usage errors exit 3; summary_only envelope free of
paths (assert). Container-level checks stay empirical admin gates (see
glinx-secure-container-deployment).

## Provenance / reference implementation

EDDiE v0.1.3, commit 60dc840: eddie/gateway.py (Request, validate_policy,
Gateway.evaluate/handle, ExecutionSpec, AuditLog, MockExecutor, scaffold
CLI), ops/gateway_policy.example.json (TEMPLATE ONLY),
ops/run_readonly_docker.sh; tests/test_gateway_v013.py. VERIFIED: request/
policy/spec/audit logic + runner fail-closed behavior. PROPOSED: deployed
service identity, transport, OS-enforced separation.
