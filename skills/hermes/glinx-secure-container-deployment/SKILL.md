---
name: glinx-secure-container-deployment
description: "Use for hardened container images, mounts and quotas."
version: 1.0.0
author: Hermes Agent (EDDiE v0.1.2-0.1.3 EDD-036/038/039/040)
license: MIT
metadata:
  hermes:
    tags: [glinx, docker, hardening, supply-chain, quota, rootless]
    related_skills: [glinx-restricted-execution-gateway, glinx-acceptance-testing]
---

# Secure Container Deployment Pattern

## When to Use

Packaging an application for execution in a hardened container where the
runtime must be non-root, immutable, minimally mounted, and quota-bound —
and where the developing account may NOT have docker/root access. Verified
declaratively in EDDiE v0.1.2–0.1.3; OS enforcement is admin-gated
(PROPOSED until the checklist runs green on the target host).

## Prerequisites

- Dockerfile + deny-all .dockerignore in-repo; build script is
  administrator-run; the agent builds nothing if docker is inaccessible
  (state that, don't fake it).
- An admin procedure document (trust model + verification + rollback).

## Core procedures

1. **Supply-chain hygiene.** .dockerignore: first rule `*` (deny-all), then
   explicitly include only application trees (`src/**`, `schema/**`).
   Dockerfile replaces `COPY .` with enumerated COPYs. Build script refuses
   to run unless `grep -qx '\*' .dockerignore` passes. Exclude by name:
   .git, databases, reports, keys, .env, conversation backups, logs, venvs,
   fixtures, ssh/aws material.
2. **Immutable image authority.** Run from `image@sha256:<digest>`, never a
   mutable tag. Build manifest captures image ID (the true authority), repo
   digest, base, sha256 of every included source file, and the exported
   image's file listing (`docker export | tar -t`); post-build verification
   FAILS the build if forbidden paths (keys, .git, db, session backups)
   appear in layers. Policy validation refuses images without digests.
3. **Runtime hardening set (argv fixed by the spec):** `--rm
   --read-only --cap-drop ALL --security-opt no-new-privileges --network
   none --user <uid>:<gid>` (uid>0, nologin user baked into the image and
   matching policy), `--pids-limit`, `--memory`/`--memory-swap`, `--cpus`,
   `--ulimit nofile=…`, `--ulimit fsize=…`, `--ulimit core=0:0`,
   `--tmpfs /tmp:rw,noexec,nosuid,size=…`.
4. **Mount topology (exactly three, no more).** `host:/source:ro`,
   dedicated rw `host:/output` (DB at /output/<app>.db, reports under
   /output/reports — destinations inside the container mount, not the
   host), key file mounted read-only as a FILE (never the key directory).
   Refuse source/output equality and ancestor/descendant overlap in either
   direction on normalized paths; key reference may not live under source
   or output. Never mount the live development repository at runtime —
   code comes from the immutable image.
5. **Aggregate quota ≠ RLIMIT_FSIZE (EDD-039).** fsize caps single files
   only. Before launch verify an aggregate bound: visible user/group quota
   on the output filesystem, OR a dedicated volume whose total size ≤ 1.5×
   the policy storage_mb; if neither can be proven, REFUSE to run.
   Document that real quota provisioning is admin work and remains
   unverified until empirically tested.
6. **Four-identity trust model (EDD-040).** Human administrator /
   unprivileged agent / trusted gateway service identity / container
   runtime uid — each with explicit authorities and file ownership
   (policy 0640 admin-only; agent not in docker group). Rules to state
   verbatim in ops docs: Docker contexts alone are NOT authorization
   boundaries; manual read-only mounting alone is insufficient for
   corporate deployment; never recommend globally enabling setuid bwrap or
   disabling AppArmor.
7. **Rootless feasibility checks before promising isolation:** subuid/
   subgid ranges + newuidmap/newgidmap installed; user linger enabled;
   cgroup v2 controller delegation (WITHOUT it, CPU/memory/pids limits are
   NOT enforced — verify `docker stats` reports real numbers); slirp4netns
   optional for egress control; XFS project quota for aggregate storage.
8. **Empirical acceptance = 18-point checklist** (source write refused,
   ro rootfs, host paths unreachable, symlink substitution, network/DNS/IP
   blocked, host services inaccessible, non-root, cap-empty,
   no-new-privs, no docker.sock, memory limit bites, quota bites, key ro
   and absent from outputs, gateway authz enforced, result retrieval gated,
   source integrity after scan). Encode as real probes that SKIP with the
   exact blocker string when the host cannot run them — skips are
   blockers, never passes.

## Known failure modes

- `COPY .` + weak .dockerignore shipping .git/keys/dbs into layers.
- Believing a mutable tag pins anything; digest must be the policy value.
- Claiming RLIMIT_FSIZE is a storage quota.
- Testing mounts as `/source` when docker strings are `host:/source:ro`
  (assert endswith).
- Dev-env blockers (AppArmor unprivileged-userns restriction, non-setuid
  bwrap, docker.sock permissions) — record exact strings, gate tests with
  skipUnless(reason), keep every unprivileged control working, and hand
  admins the provisioning procedure.

## Validation

Declarative tests now: deny-all baseline, include-list, Dockerfile policy
(no :latest, non-root, exec form), spec argv shape (hardening flags,
three mounts, db/report paths), runner has zero project mounts and zero
env-var authority forms. Empirical tests (the 18-point checklist) on a host
where docker runs — record VERIFIED with output or SKIPPED with blocker.

## Provenance / reference implementation

EDDiE v0.1.3, commit 60dc840: Dockerfile, .dockerignore,
scripts/build_image.sh, ops/run_readonly_docker.sh, ops/ADMIN_BOUNDARY.md,
tests/test_image_v013.py, tests/test_isolation_v013.py (TestIsolationContainer18).
Declarative layer VERIFIED; OS-enforcement PROPOSED on this host.
