# EDDiE — Administrator Boundary & Deployment Procedure (v0.1.3)

Scope: the complete set of host-side decisions and changes required to
run EDDiE against corporate data behind an OS-enforced boundary, built
around the v0.1.3 execution gateway (EDD-033/037–040). Written for a
human administrator. **The GLINX agent must not perform any step in
this file.** Granting the agent sudo, Docker group membership, or
kernel/security change rights is out of scope and defeats the design.

## 1. Trust architecture (four identities — do not collapse them)

| Identity | Role | Authority |
|---|---|---|
| **Human administrator** | provisions everything below; approves each dataset & operation class | sudo (break-glass only) |
| **GLINX agent account** (e.g. `glinx-agent`) | submits structured gateway *requests* naming dataset IDs only | read: policy *decisions*; write: its own request files |
| **Trusted gateway service identity** (e.g. `eddie-gw`) | owns the policy file, gateway code copy, audit log; renders execution specs; invokes the runner | docker access (scoped); cannot read corporate sources interactively (only via mounts it configures from policy) |
| **EDDiE runtime identity** (container `uid 10001`, `--user`) | executes the immutable image inside one container | `/source` ro, `/output` rw, key file ro — nothing else |

Rules:

* Agents never touch Docker, the policy file, execution specs, mounts,
  images, identities, limits or security flags. They submit
  `{request_id, agent_id, dataset_id, operation, options}` to the
  gateway and receive decisions/results as permitted by
  `result_exposure`.
* A **Docker context alone is not an authorization boundary.** Anyone
  with any Docker daemon access can mount arbitrary host paths; the
  daemon socket must be reachable only by `eddie-gw`, never by the
  agent account.
* The gateway binary/policy/audit paths must be owned by `eddie-gw`
  (or root) and mode `0640`/`0750` or stricter against the agent
  account; the agent's code checkout is not the executed code — the
  image is.
* Pseudonym keys (EDD-032) are provisioned per dataset by the admin at
  the policy's `key_reference` path (mode `0400`, owner `eddie-gw`),
  never under a dataset source or output path, and mounted read-only
  at `/run/eddie/keys/pseudo.key`. Corporate mode fails closed without
  them; there is no ephemeral fallback.

## 2. Verified blocker on this host (re-confirmed 2026-12-05)

```
$ sysctl kernel.apparmor_restrict_unprivileged_userns
kernel.apparmor_restrict_unprivileged_userns = 1
$ ls -l /usr/bin/bwrap        # not present as setuid-root helper
$ docker info
permission denied while trying to connect to the Docker API at unix:///var/run/docker.sock
```

Consequence: **no OS-enforced boundary exists for this account today.**
Synthetic development continues under application-level guards
(SafeRoot, ulimits) — which are NOT a corporate boundary. Corporate
pilots are release-blocked until Section 4 is completed and Section 6
verification passes. Do **not** "fix" this by disabling AppArmor, by
`chmod u+s /usr/bin/bwrap` globally, or by adding the agent to the
`docker` group.

## 3. Installation prerequisites (admin, one-time)

1. Dedicated accounts: `eddie-gw` (gateway service, no sudo),
   `glinx-agent` (agent, no docker, no read on `/etc/eddie`).
2. Docker reachable by `eddie-gw` ONLY — either
   * root-mode: `eddie-gw` in group `docker` (socket `0660 docker`),
     agent NOT in the group; or
   * **rootless Docker as `eddie-gw`** — feasibility checklist:
     - `/etc/subuid` + `/etc/subgid` entries with ≥65536 ids for
       `eddie-gw`; `newuidmap`/`newgidmap` present (`uidmap` package);
     - `loginctl enable-linger eddie-gw`; user systemd at session up;
     - `slirp4netns` available if any network is ever needed (EDDiE
       runs `--network none`, so optional);
     - **cgroup v2 unified hierarchy AND delegation** for the user
       session: `stat -fc %T /sys/fs/cgroup` = `cgroup2fs`;
       `cat /sys/fs/cgroup/user.slice/user-<uid>.slice/cgroup.controllers`
       includes `cpu memory pids` — otherwise `--cpus/--memory/
       --pids-limit` are NOT enforced and the pilot must not proceed;
     - XFS project quota (or equivalent) available for output storage
       (Section 5).
3. Review the release; build the image and record its immutable ID:
   `scripts/build_image.sh 0.1.3` → note
   `image_id_IMMUTABLE_AUTHORITY` from `image_manifest_0.1.3.json`.
   Mutable tags are convenience only; **the policy pins the digest.**
4. Install gateway-side artifacts owned by `eddie-gw`:
   `/etc/eddie/policy.json` (template:
   `ops/gateway_policy.example.json`; mode `0640`),
   `/var/log/eddie/audit.jsonl`, a code copy at
   `/opt/eddie-gateway` (checkout of the reviewed commit, owned
   `eddie-gw:eddie-gw`, `0750`).
5. Per dataset: provision source (read-only view), output
   (quota-capped, Section 5), key (`install -m 400 -o eddie-gw`), and
   register them in the policy with an explicit enterprise `scope`,
   `run_user` matching the image (`10001`), limits,
   `result_exposure`, and the image **digest**.

## 4. Operation flow per execution

1. Agent writes a request JSON naming only `dataset_id` + `operation`
   (e.g. `discover.incremental`) and hands it to `eddie-gw` (queue
   directory, service call, or ticket — deployment choice).
2. `eddie-gw` (human-approvable per dataset policy) evaluates:
   `python -m eddie.gateway evaluate --policy /etc/eddie/policy.json
   --request req.json --audit /var/log/eddie/audit.jsonl`
   and, when authorized, renders the spec:
   `python -m eddie.gateway spec ... --out /run/eddie/specs/<id>.json`.
3. Runner executes ONLY that digest-verified spec:
   `ops/run_readonly_docker.sh --spec /run/eddie/specs/<id>.json`.
   It re-validates the spec structurally (root uid refused,
   `--privileged`/`--cap-add`/docker.sock/host-network refused, exactly
   three mounts: `/source` ro, `/output` rw, key ro), verifies the
   aggregate storage bound (Section 5), and fails closed otherwise.
4. Results land in `/output` (`eddie.db`, `reports/`). Per
   `result_exposure=summary_only`, agents receive summary digests and
   must be granted explicit read access to specific report artifacts
   for `full` — never the raw database by default.

## 5. Aggregate storage enforcement (EDD-039)

`RLIMIT_FSIZE` caps single files only. The admin must provide an
aggregate bound on `/output`, and the runner verifies one of:

* user/group/project quota on the output filesystem (`quota -u -Q`
  visible for the runtime uid), or
* a dedicated volume/quota whose total size ≤ 1.5× the policy
  `limits.storage_mb` (sized to accommodate SQLite + reports with
  headroom, e.g. 10 GiB policy on a 10 GiB XFS project quota).

No verifiable bound → runner refuses (exit 3). Verify quota is real
before corporate execution; re-check after storage changes.

## 6. Independent boundary verification (admin performs, agent may witness)

Run as `eddie-gw` on the provisioned host, then confirm each result.
`tests/test_isolation.py` automates these checks and SKIPS with the
reason above until the boundary exists — a skip is a blocker, not a
pass.

1. Write to `/source` refused (container `touch /source/x` fails).
2. Container root filesystem read-only (`--read-only` effective).
3. Unrelated host paths absent (no `/etc/shadow`, `/home/*` inside).
4. Source/output overlap configs refused by policy validation.
5. Symlink/traversal attempts on source cannot escape (`../`,
   absolute-link substitution) — SafeRoot + ro mount.
6. Network: `python -c "import socket;socket.create_connection(('example.com',80),2)"` inside container → must FAIL.
7. DNS and direct-IP both blocked (same check, IP form `8.8.8.8`).
8. Host services inaccessible (connect to a host listener → fail).
9. `id -u` inside = 10001 (non-root).
10. `capsh --print` inside: no capabilities (cap-drop ALL).
11. Privilege escalation prohibited (`no-new-privileges`; setuid bit
    cannot grant — try a setuid binary copy → EPERM).
12. No Docker socket inside (mount list has exactly 3 entries).
13. Resource limits effective: memory bomb gets OOM-killed before the
    host notices; fork bomb hits `--pids-limit`.
14. Aggregate output quota enforced: fill attempt past quota fails
    (EDD-039), not just past `fsize`.
15. Key file read-only inside; not copied into `/output` by a full
    run; absent from reports and DB (raw-value audit script).
16. Unauthorized gateway requests refused (unlisted agent, foreign
    dataset, unknown operation, any forbidden field).
17. Results not retrievable by an unlisted principal (exposure policy
    + filesystem ACLs on `/output`).
18. Source integrity unchanged: manifest hash before/after scan equal.

Record outputs next to the pilot authorization. **Manual read-only
mounting alone (DAC only) is NOT sufficient for corporate deployment**
— it is at best interim for non-sensitive synthetic data, and must be
documented as such.

## 7. Rollback

* Stop pilots: `chmod 000 /etc/eddie/policy.json` (gateway fails closed
  on unreadable policy) and stop the `eddie-gw` service.
* Remove gateway docker access: drop `eddie-gw` from `docker` group /
  stop rootless dockerd; audit who else had access.
* Output and audit directories are data-retention decisions, not
  cleanup steps — preserve until review.
* Never "roll back" by loosening AppArmor/limits.

## 8. Explicit authorization gate

Corporate pilot may begin ONLY when ALL hold, each recorded:

- [ ] Section 6 executed on the actual host, all 18 checks pass
      (`tests/test_isolation.py` green, zero skips)
- [ ] policy pins image by digest matching the reviewed build manifest
- [ ] aggregate storage bound verified for the actual output path
- [ ] per-dataset key provisioned (0400, outside source/output), scope
      explicit; corporate mode verified fail-closed
- [ ] agent account proven to have no Docker/policy/spec write access
- [ ] named human approver, dataset, scope, expiry, and data-handling
      terms for results in the pilot record

Absent any item: **NO-GO** for corporate data. Synthetic-mode
development and testing proceed under the application-level guards and
are not affected by this gate.
