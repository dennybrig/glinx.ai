# EDDiE — Administrator Boundary Procedure (v0.1.2)

Scope: the ONE set of host changes required to give EDDiE an
OS-enforced read-only execution boundary for corporate-data pilots.
Written for a human administrator. **The EDDiE operator/agent must not
perform any step in this file**, and must not be given sudo, Docker
group membership, or the ability to change kernel/security settings
just to run EDDiE.

## Verified blocker on this host (2026-12-05)

```
$ sysctl kernel.apparmor_restrict_unprivileged_userns
kernel.apparmor_restrict_unprivileged_userns = 1
$ ls -l /usr/bin/bwrap
-rwsr-xr-x ... MISSING  (bwrap is NOT setuid-root; unprivileged userns denied)
$ docker info
permission denied while trying to connect to the Docker API at
unix:///var/run/docker.sock
```

Consequence: neither Docker nor Bubblewrap can create the boundary for
the service user. Synthetic development continues under the
application-level guards (SafeRoot + ulimits); **corporate-data pilots
are release-blocked until one of the options below is in place.**

## Option A — dedicated Docker access (recommended)

1. Create a dedicated service account, e.g. `eddie-svc`, no sudo.
2. Create a `docker-eddie` rootless-scope: add `eddie-svc` ONLY to a
   dedicated Docker context the admin controls, OR expose a
   rootless Docker socket owned by `eddie-svc`:
   `loginctl enable-linger eddie-svc` then run dockerd rootless as
   that user. Do NOT add any AI/agent account to the `docker` group.
3. Prepare an output directory owned by `eddie-svc`, on a filesystem
   where quota can cap growth (e.g. xfs project quota, size >= 4 GiB
   cap): `mkdir -p /srv/eddie-out && chown eddie-svc /srv/eddie-out`.
4. Prepare each authorized source as a read-only view for
   `eddie-svc` (bind mount `ro` or ACL); never point EDDiE at a
   writable corporate mount.
5. Build the image from the reviewed project tree (Dockerfile in the
   repo; stdlib-only, no network needed at runtime):
   `docker build -t eddie:0.1.2 .` as the admin.
6. Verify the boundary once, as `eddie-svc`:
   - `ops/run_readonly_docker.sh /authorized/src /srv/eddie-out/run1 --dry-run`
     must complete with zero writes outside `/output`.
   - Inside a test container: `python -c "import socket;socket.create_connection(('example.com',80),2)"` must FAIL (network none).
   - `id -u` inside must be non-zero (non-root).
   - `docker ps` from inside must fail (no socket mounted).
7. Record the verification output next to the pilot authorization.

## Option B — Bubblewrap with admin enablement

Admin action (pick ONE; do not disable AppArmor globally):
- `chmod u+s /usr/bin/bwrap` (setuid bwrap; Ubuntu-documented mode), or
- a scoped AppArmor profile allowing unprivileged userns for the
  `eddie-svc` profile only.

Then `ops/run_readonly_docker.sh`'s commented bwrap invocation becomes
the runner; verify network isolation with the same python socket test.

## Option C — interim manual control (no new kernel/docker capability)

Run EDDiE as `eddie-svc` against a source directory that `eddie-svc`
can only read (owned by another uid, mode `o+rX`), with the pilot
operator physically mounting the corporate share read-only for the
duration. This is the weakest option: it relies on DAC permissions and
operator procedure, and must be documented as such in the pilot record.

## Ongoing requirements regardless of option

- Sources always read-only; output on quota-capped storage.
- Container/sandbox runs always `--network none` (or equivalent).
- Pseudonym key (EDD-014) provisioned by the admin into
  `$EDDIE_PSEUDO_KEY_FILE` (mode 0400, owned by `eddie-svc`, outside
  all discovery sources); rotation per SECURITY.md key-rotation
  section; key never enters Git, logs or reports.
- Any change to the runner flags (`--cap-drop`, `--read-only`,
  `--network`, mounts) requires re-verification of the four checks in
  step A.6 and an update to the pilot record.
