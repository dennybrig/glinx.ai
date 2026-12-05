#!/usr/bin/env bash
# EDDiE v0.1.3 — boundary runner (EDD-037/038/039).
#
# The runner executes EXACTLY one administrator-rendered execution
# specification and nothing else:
#
#   run_readonly_docker.sh --spec /path/to/exec_spec.json
#
# The spec is produced by the gateway from the administrator policy
# (see ops/gateway_policy.example.json, eddie/gateway.py):
#   .venv/bin/python -m eddie.gateway spec \
#       --policy /etc/eddie/policy.json --request <request.json> \
#       --out /path/to/exec_spec.json
#
# What was REMOVED versus v0.1.2 (EDD-037): positional source/output,
# trailing EDDiE arguments, EDDIE_IMAGE / EDDIE_UID / EDDIE_GID
# overrides, and the live-repository mount. The agent cannot select an
# image, identity, path, mount, limit or security flag; argv comes only
# from the digest-verified spec, and the application executes from the
# immutable image (EDD-036), not from the checkout.
#
# STATUS ON THIS HOST (verified blocker, re-confirmed 2026-12-05):
#   * kernel.apparmor_restrict_unprivileged_userns = 1 (Ubuntu 24.04)
#   * /usr/bin/bwrap is NOT setuid-root
#   * this account cannot access /var/run/docker.sock
# => No OS-enforced boundary exists WITHOUT the administrator
#    procedure in ops/ADMIN_BOUNDARY.md. The agent must not perform
#    it; never disable AppArmor; never grant Docker group membership.
set -euo pipefail

fail() { echo "RUNNER FAIL: $*" >&2; exit 3; }

# ---------- strict argument parsing: only --spec is accepted ----------
SPEC=""
while [ $# -gt 0 ]; do
  case "$1" in
    --spec) [ $# -ge 2 ] || fail "--spec requires a path"; SPEC="$2"; shift 2 ;;
    *) fail "argument not accepted: '$1' (this runner takes only --spec <execution_spec.json>)" ;;
  esac
done
[ -n "$SPEC" ] || fail "usage: run_readonly_docker.sh --spec <execution_spec.json>"
[ -f "$SPEC" ] || fail "spec not found: $SPEC"

PROJECT_DIR="$(cd "$(dirname "$0")/.." && pwd)"
PYTHON="$PROJECT_DIR/.venv/bin/python"
[ -x "$PYTHON" ] || PYTHON="$(command -v python3)"

# ---------- verify the spec: digest + independent re-validation -------
export PYTHONPATH="$PROJECT_DIR${PYTHONPATH:+:$PYTHONPATH}"
SPEC_CHECK="$("$PYTHON" - "$SPEC" <<'PY'
import json, sys
from pathlib import Path
from eddie.gateway import ExecutionSpec
doc = json.loads(Path(sys.argv[1]).read_text("utf-8"))
spec = ExecutionSpec(**{**doc["spec"], "argv": tuple(doc["spec"]["argv"])})
spec.validate()                      # structural re-validation
if spec.digest() != doc["spec_digest"]:
    raise SystemExit("digest mismatch")
joined = [str(a) for a in spec.argv]
i = joined.index("-v")
print(spec.run_uid, spec.run_gid,
      joined[i + 1].split(":")[0], joined[i + 3].split(":")[0],
      spec.limits["storage_mb"], spec.digest())
PY
)" || fail "spec failed validation or digest verification (tampered, stale, or rendered from a different policy)"
read -r SPEC_UID SPEC_GID SPEC_SRC SPEC_OUT SPEC_STORAGE SPEC_DIGEST <<EOF2
$SPEC_CHECK
EOF2

# ---------- preflight (fail closed) ------------------------------------
command -v docker >/dev/null 2>&1 || fail "docker CLI not found"
docker info >/dev/null 2>&1 || fail "docker daemon not accessible to uid $(id -u) - KNOWN BLOCKER; an administrator must provision the gateway service identity per ops/ADMIN_BOUNDARY.md before any corporate run"
[ -d "$SPEC_SRC" ] || fail "policy source path missing: $SPEC_SRC"
[ -d "$SPEC_OUT" ] || fail "policy output dir must be pre-provisioned by the administrator: $SPEC_OUT"
[ "$SPEC_UID" != "0" ] && [ "$SPEC_GID" != "0" ] || fail "uid/gid 0 refused"

# ---------- EDD-039: aggregate storage quota verification --------------
# RLIMIT_FSIZE caps single files only. The output directory MUST live on
# a filesystem with an aggregate bound: either a quota (checked for a
# block limit) or a dedicated volume whose total size is within 1.5x of
# the policy limit. No verifiable bound -> refuse to run (fail closed).
FS_SIZE_MB=$("$PYTHON" -c "import os,sys; s=os.statvfs(sys.argv[1]); print(int(s.f_blocks*s.f_frsize/1048576))" "$SPEC_OUT")
if command -v quota >/dev/null 2>&1; then
  if quota -u -Q "$SPEC_UID" 2>/dev/null | grep -qE "^/dev"; then
    echo "storage control: user quota detected on output filesystem"
  elif [ "$FS_SIZE_MB" -le $(( SPEC_STORAGE * 3 / 2 )) ]; then
    echo "storage control: dedicated output volume ${FS_SIZE_MB}MB <= 1.5x policy limit ${SPEC_STORAGE}MB"
  else
    fail "EDD-039: no user quota for uid $SPEC_UID and output filesystem (${FS_SIZE_MB}MB) exceeds 1.5x policy storage limit (${SPEC_STORAGE}MB). Provision an admin quota or a dedicated volume; refusing to run"
  fi
elif [ "$FS_SIZE_MB" -le $(( SPEC_STORAGE * 3 / 2 )) ]; then
  echo "storage control: dedicated output volume ${FS_SIZE_MB}MB <= 1.5x policy limit ${SPEC_STORAGE}MB"
else
  fail "EDD-039: cannot verify an aggregate storage bound for $SPEC_OUT (no quota tooling, filesystem ${FS_SIZE_MB}MB exceeds 1.5x policy limit ${SPEC_STORAGE}MB); refusing to run"
fi

echo "runner: spec $SPEC_DIGEST uid=$SPEC_UID:$SPEC_GID verified; launching containerized run" >&2

# ---------- execute the verified argv, no modifications ---------------
"$PYTHON" - "$SPEC" <<'PY'
import json, subprocess, sys
from pathlib import Path
doc = json.loads(Path(sys.argv[1]).read_text("utf-8"))
raise SystemExit(subprocess.run(list(doc["spec"]["argv"])).returncode)
PY
