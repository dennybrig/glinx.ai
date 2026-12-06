# GLINX Restricted Execution Gateway — SOPHiE integration (v0.1.0)

Status: **integration documentation only.** No gateway is deployed and no
privileged infrastructure was created for SOPHiE v0.1.0 (assignment
constraint). Nothing here authorizes corporate processing.

## What the gateway is

The GLINX restricted execution gateway (see
`/home/glinx-admin/Desktop/EDDiE/ops/ADMIN_BOUNDARY.md` and the
`glinx-restricted-execution-gateway` skill) is the component that runs a
requested privileged operation inside an OS-enforced boundary (user
namespace, read-only mounts, dropped capabilities) and returns a signed
attestation of what was actually enforced. On this host the boundary is
**not established** (`kernel.apparmor_restrict_unprivileged_userns=1`,
bwrap not setuid, docker.sock access denied), so SOPHiE runs exclusively
in synthetic mode, and corporate mode fails closed **inside SOPHiE itself**
(`sophie/security/mode.py`, exit 5) without needing the gateway.

## How SOPHiE would request a restricted run

1. SOPHiE never asks for privilege itself. A human supervisor submits a
   run request to the gateway: corpus mount path (read-only), output
   directory, resource caps (CPU, memory, wall time, file-size budget).
2. The gateway executes exactly:
   `sophie build --db <output-dir>/fabric.db --report <mount>/eddie_report.json --corpus <mount> --max-file-mb <cap>`
   inside the boundary, with `SOPHIE_MODE=corporate` and
   `SOPHIE_PILOT_AUTHORIZATION_FILE` pointing at the signed authorization
   the gateway verified.
3. SOPHiE's own fail-closed gate (`corporate_gate()`) still runs first:
   mode must be `corporate`, the authorization file must exist, carry the
   marker `SOPHIE-CORPORATE-PILOT`, and be non-group/other-writable. A
   gateway misconfiguration therefore cannot silently open corporate
   processing — two independent checks must pass.
4. The gateway returns exit code + attestation. SOPHiE's documented exit
   semantics (0/1/2/3/4/5/6) are the machine-readable contract; exit 5
   from inside a gateway run means SOPHiE refused despite the request.

## Interfaces the gateway can rely on

- All inputs are explicit CLI arguments (`--db`, `--report`, `--corpus`);
  SOPHiE reads nothing outside the authorized corpus root (`safe_resolve`
  fd-walk refuses escapes, including symlinked directory components).
- Output is confined to the `--db` and `--out` paths given.
- Resource ceilings: `--max-records`, `--max-file-mb` (exceeding them is
  reported as honest `partial`, exit 4 — never as success).
- No network access is required or attempted by any code path
  (stdlib + SQLite only; no external AI services).

## Trust boundaries SOPHiE does NOT claim

- The fd-walking path resolver narrows TOCTOU windows but the OS
  boundary is the real control (same documented residual as EDDiE).
- Pattern-based sensitive exclusion is a floor, not comprehensive DLP.
- Until the gateway boundary is independently established and the pilot
  authorization is signed, corporate and production verdicts are NO-GO
  regardless of test results.
