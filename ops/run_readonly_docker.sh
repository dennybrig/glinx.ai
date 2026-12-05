#!/usr/bin/env bash
# EDDiE v0.1.1 — OS-enforced read-only isolation runner (EDD-012).
#
# REQUIRES ADMIN APPROVAL ON THIS HOST (verified blocker, 2026-12-05):
#   * kernel.apparmor_restrict_unprivileged_userns = 1 (Ubuntu 24.04)
#   * /usr/bin/bwrap is NOT setuid-root
#   * current user cannot access /var/run/docker.sock
# => unprivileged user namespaces and containers are unavailable to the
#    eddie service user without one of the procedures below.
#
# AFTER ADMIN ENABLEMENT, run a discovery with the SOURCE MOUNTED READ-ONLY
# at the OS level. Output is writable only in the declared output dir.
set -euo pipefail

SRC="${1:?usage: run_readonly_docker.sh /authorized/source /output-dir [eddie args...]}"
OUT="${2:?usage: run_readonly_docker.sh /authorized/source /output-dir [eddie args...]}"
shift 2
IMAGE="${EDDIE_IMAGE:-eddie:0.1.1}"
PROJECT_DIR="$(cd "$(dirname "$0")/.." && pwd)"

exec docker run --rm \
  --name eddie-run-$$ \
  --read-only \
  --cap-drop ALL \
  --security-opt no-new-privileges \
  --pids-limit 256 \
  --memory 2g \
  --cpus 4 \
  --tmpfs /tmp:rw,noexec,nosuid,size=256m \
  -v "$SRC":/source:ro \
  -v "$OUT":/output:rw \
  -v "$PROJECT_DIR":/opt/eddie:ro \
  -w /opt/eddie \
  --entrypoint /opt/eddie/.venv/bin/python \
  "$IMAGE" -m eddie discover --source /source --full --out /output "$@"

# Alternative once an admin re-enables user namespaces (NOT currently
# possible here without changing kernel.apparmor_restrict_unprivileged_userns
# or making bwrap setuid — both admin actions):
#   bwrap --dev-bind /dev dev --proc /proc \
#         --ro-bind "$SRC" /source \
#         --ro-bind "$PROJECT_DIR" /opt/eddie \
#         --bind  "$OUT" /output \
#         --unshare-net --unshare-pid --die-with-parent \
#         /opt/eddie/.venv/bin/python -m eddie discover --source /source ...
